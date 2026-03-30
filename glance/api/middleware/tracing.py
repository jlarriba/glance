# Copyright 2024 OpenStack Foundation
# All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""OpenTelemetry WSGI tracing middleware for Glance."""

from oslo_config import cfg
from oslo_log import log as logging
import webob.dec
import webob.exc

from glance.common import wsgi

CONF = cfg.CONF
LOG = logging.getLogger(__name__)


class TracingMiddleware(wsgi.Middleware):
    """WSGI middleware that creates OpenTelemetry spans for each request.

    This middleware extracts W3C TraceContext headers from incoming requests,
    creates a span covering the request lifecycle, and injects trace context
    into the response headers.

    When ``[tracing] enabled`` is False, this middleware is a
    no-op passthrough.
    """

    def __init__(self, application):
        super(TracingMiddleware, self).__init__(application)
        self._tracing_enabled = False
        self._tracer = None
        self._propagator = None
        self._setup_tracing()

    def _setup_tracing(self):
        try:
            if not CONF.tracing.enabled:
                return
        except cfg.NoSuchGroupError:
            return
        except cfg.NoSuchOptError:
            return

        try:
            from opentelemetry.propagate import get_global_textmap
            from opentelemetry import trace

            self._tracer = trace.get_tracer('glance.api')
            self._propagator = get_global_textmap()
            self._tracing_enabled = True
        except ImportError:
            LOG.warning('OpenTelemetry packages not available. '
                        'Tracing middleware will be a no-op.')

    @webob.dec.wsgify
    def __call__(self, req):
        """Short-circuit to the next app when tracing is disabled."""
        if not self._tracing_enabled:
            return req.get_response(self.application)
        response = self.process_request(req)
        if response:
            return response
        response = req.get_response(self.application)
        response.request = req
        try:
            return self.process_response(response)
        except webob.exc.HTTPException as e:
            return e

    def process_request(self, req):
        if not self._tracing_enabled:
            return None

        from opentelemetry import context as otel_context
        from opentelemetry import trace

        # Extract trace context from incoming request headers
        carrier = {}
        for key in ('traceparent', 'tracestate'):
            value = req.headers.get(key)
            if value:
                carrier[key] = value

        ctx = self._propagator.extract(carrier=carrier)

        # Build span name
        method = req.method
        path = req.path_info or '/'
        span_name = 'HTTP %s %s' % (method, path)

        # Start a new span
        span = self._tracer.start_span(
            span_name,
            context=ctx,
            kind=trace.SpanKind.SERVER,
        )

        # Set span attributes
        span.set_attribute('http.method', method)
        span.set_attribute('http.url', req.url)
        span.set_attribute('http.route', path)
        user_agent = req.user_agent
        if user_agent:
            span.set_attribute('http.user_agent', user_agent)

        # OpenStack-specific attributes
        request_id = req.headers.get('X-Openstack-Request-ID')
        if request_id:
            span.set_attribute('openstack.request_id', request_id)

        project_id = req.headers.get('X-Project-Id')
        if project_id:
            span.set_attribute('openstack.project_id', project_id)

        user_id = req.headers.get('X-User-Id')
        if user_id:
            span.set_attribute('openstack.user_id', user_id)

        # Attach span to context and store token in environ for cleanup
        new_ctx = trace.set_span_in_context(span, ctx)
        token = otel_context.attach(new_ctx)

        req.environ['otel.span'] = span
        req.environ['otel.token'] = token

        return None

    def process_response(self, resp):
        if not self._tracing_enabled:
            return resp

        from opentelemetry import context as otel_context
        from opentelemetry.trace import StatusCode

        span = resp.request.environ.get('otel.span')
        token = resp.request.environ.get('otel.token')

        if span is None:
            return resp

        try:
            status_code = resp.status_int
            span.set_attribute('http.status_code', status_code)

            if status_code >= 500:
                span.set_status(StatusCode.ERROR,
                                'HTTP %d' % status_code)

            # Inject trace context into response headers
            response_carrier = {}
            self._propagator.inject(carrier=response_carrier)
            for key, value in response_carrier.items():
                resp.headers[key] = value
        finally:
            span.end()
            if token is not None:
                otel_context.detach(token)

        return resp
