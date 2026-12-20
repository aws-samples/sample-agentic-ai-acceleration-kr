// Viewer request, every app host. CloudFront has already checked the signed
// cookies by the time this runs. Two things are decided here, both from the
// KeyValueStore the platform server writes:
//   - WHICH content: the host's first label -> a prefix in the bucket.
//   - whether the pass is too OLD: the server stamps `nb:<app>` (one app) or
//     `nb:*` (everyone) when who-may-open changes. A pass issued before the
//     stamp is sent back through the platform, which decides again.
import cf from 'cloudfront';

const pointers = cf.kvs();
// Must equal ISSUED_SLACK in server/services/app_site_store.py.
const ISSUED_SLACK = 60;

// When the pass was issued, from the policy CloudFront has just verified.
// A pass that does not say is treated as the oldest possible.
function issuedAt(request) {
  try {
    const raw = request.cookies['CloudFront-Policy'].value
      .replace(/-/g, '+').replace(/_/g, '=').replace(/~/g, '/');
    const policy = JSON.parse(Buffer.from(raw, 'base64').toString('utf8'));
    return policy.Statement[0].Condition.DateGreaterThan['AWS:EpochTime'] + ISSUED_SLACK;
  } catch (e) {
    return 0;
  }
}

async function stamp(key) {
  if (!(await pointers.exists(key))) return 0;
  const value = await pointers.get(key);
  if (!/^[0-9]+$/.test(value)) throw new Error('Invalid revocation timestamp');
  return Number(value);
}

// A path that could mean something other than what it reads as. CloudFront
// does not decode or resolve these today; refusing the encoded forms keeps
// that true if it ever does. Checked lowercase, so %2E and %2e match alike.
const UNSAFE_PATH_PARTS = ['..', '//', '\\', '%2e', '%2f', '%5c', '%00', '%25'];

function unsafePath(uri) {
  const lower = uri.toLowerCase();
  return UNSAFE_PATH_PARTS.some(function (part) { return lower.indexOf(part) !== -1; });
}

function answer(status, text) {
  return {
    statusCode: status,
    statusDescription: text,
    headers: { 'cache-control': { value: 'no-store' }, 'content-type': { value: 'text/plain; charset=utf-8' } },
    body: { encoding: 'text', data: text },
  };
}

async function handler(event) {
  const request = event.request;
  const host = request.headers.host ? request.headers.host.value.toLowerCase() : '';
  const label = host.split('.')[0];

  let prefix;
  try {
    prefix = await pointers.get(label);
  } catch (e) {
    // No pointer: never published, suspended, or deleted.
    return answer(404, 'Not Found');
  }

  const app = label.endsWith('--preview') ? label.slice(0, -9) : label;
  let notBefore;
  try {
    const forApp = await stamp('nb:' + app);
    const forAll = await stamp('nb:*');
    notBefore = Math.max(forApp, forAll);
  } catch (e) {
    return answer(503, 'Service Unavailable');
  }
  if (notBefore && issuedAt(request) < notBefore) {
    // The same page an unsigned request gets: it takes the browser to the
    // platform and back, with a fresh pass if the person may still have one.
    request.uri = '/__site/denied.html';
    return request;
  }

  let uri = request.uri;
  if (unsafePath(uri)) {
    return answer(400, 'Bad Request');
  }
  const last = uri.substring(uri.lastIndexOf('/') + 1);
  if (last === '') {
    uri += 'index.html';
  } else if (last.indexOf('.') === -1) {
    // A path that is not a file is a client-side route: the app's own page handles it.
    uri = '/index.html';
  }
  request.uri = '/sites/' + prefix + uri;
  return request;
}
