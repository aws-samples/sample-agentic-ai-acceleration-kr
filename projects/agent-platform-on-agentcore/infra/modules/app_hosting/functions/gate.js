// Viewer request on /__gate/*. One address exists here: /__gate/enter, which is
// handed to the platform server's /api/apps/gate/enter with its query string.
// Nothing else on the platform is reachable through an app's host.
function handler(event) {
  const request = event.request;
  if (request.uri !== '/__gate/enter' || request.method !== 'GET') {
    return { statusCode: 404, statusDescription: 'Not Found', headers: { 'cache-control': { value: 'no-store' } } };
  }
  request.uri = '/api/apps/gate/enter';
  return request;
}
