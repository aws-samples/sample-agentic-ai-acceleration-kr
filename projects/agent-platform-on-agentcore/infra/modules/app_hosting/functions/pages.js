// Viewer request on /__site/*. This path takes no pass, so it answers with
// exactly the two pages the distribution shows itself ("no pass", "no such
// file") and nothing else under it.
const PAGES = ['/__site/denied.html', '/__site/404.html'];

function handler(event) {
  const request = event.request;
  if (PAGES.indexOf(request.uri) !== -1 && request.method === 'GET') {
    return request;
  }
  return { statusCode: 404, statusDescription: 'Not Found', headers: { 'cache-control': { value: 'no-store' } } };
}
