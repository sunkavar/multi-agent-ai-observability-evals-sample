'use strict';
// Request context: tag the current span with the caller's user and session IDs, and name it after the route.

let trace = null;
try {
  // Present when the app is installed with its dependencies; the ADOT SDK loaded through NODE_OPTIONS
  // registers the global tracer provider that this API talks to.
  ({ trace } = require('@opentelemetry/api'));
} catch (err) {
  // running without OpenTelemetry (e.g. a plain local run): spans are simply not tagged
}

const HEADERS = { 'x-vegaseats-user-id': 'user.id', 'x-vegaseats-session-id': 'session.id' };

function addRequestContext(request, reply, done) {
  if (trace) {
    const span = trace.getActiveSpan();
    // Name the server span after the route ("POST /recommendations"), not the method alone.
    const route = request.routeOptions && request.routeOptions.url;
    if (span && route) {
      span.updateName(`${request.method} ${route}`);
      span.setAttribute('http.route', route);
    }
    if (span) {
      for (const [header, attribute] of Object.entries(HEADERS)) {
        const value = request.headers[header];
        if (value) span.setAttribute(attribute, value);
      }
    }
  }
  done();
}

module.exports = { addRequestContext };
