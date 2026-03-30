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

from unittest import mock

from oslo_config import cfg
import webob

from glance.common import tracing
from glance.tests import utils as test_utils

CONF = cfg.CONF


def _make_middleware(enabled=False):
    """Create a TracingMiddleware with a stub application."""
    tracing.register_opts(CONF)
    CONF.set_override('enabled', enabled, group='tracing')

    # Import here so config is registered first
    from glance.api.middleware import tracing as tracing_mw

    app = webob.Response('OK')
    middleware = tracing_mw.TracingMiddleware(app)
    return middleware


class TestTracingMiddlewareDisabled(test_utils.BaseTestCase):
    def setUp(self):
        super(TestTracingMiddlewareDisabled, self).setUp()
        self.middleware = _make_middleware(enabled=False)

    def test_tracing_not_enabled(self):
        self.assertFalse(self.middleware._tracing_enabled)

    def test_process_request_noop(self):
        req = webob.Request.blank('/v2/images')
        result = self.middleware.process_request(req)
        self.assertIsNone(result)
        # No span should be stored in environ
        self.assertNotIn('otel.span', req.environ)

    def test_process_response_noop(self):
        req = webob.Request.blank('/v2/images')
        resp = webob.Response()
        resp.request = req
        result = self.middleware.process_response(resp)
        self.assertEqual(resp, result)

    def test_factory_returns_filter(self):
        from glance.api.middleware import tracing as tracing_mw
        filter_func = tracing_mw.TracingMiddleware.factory({})
        app = webob.Response('OK')
        middleware = filter_func(app)
        self.assertIsInstance(middleware, tracing_mw.TracingMiddleware)


class TestTracingMiddlewareEnabled(test_utils.BaseTestCase):
    def setUp(self):
        super(TestTracingMiddlewareEnabled, self).setUp()
        tracing.register_opts(CONF)
        CONF.set_override('enabled', True, group='tracing')

        # Mock the OTEL imports and tracer
        self.mock_tracer = mock.MagicMock()
        self.mock_span = mock.MagicMock()
        self.mock_tracer.start_span.return_value = self.mock_span
        self.mock_propagator = mock.MagicMock()
        self.mock_propagator.extract.return_value = mock.MagicMock()

        patcher_trace = mock.patch(
            'opentelemetry.trace.get_tracer',
            return_value=self.mock_tracer)
        patcher_propagator = mock.patch(
            'opentelemetry.propagate.get_global_textmap',
            return_value=self.mock_propagator)
        patcher_trace.start()
        patcher_propagator.start()
        self.addCleanup(patcher_trace.stop)
        self.addCleanup(patcher_propagator.stop)

        from glance.api.middleware import tracing as tracing_mw
        app = webob.Response('OK')
        self.middleware = tracing_mw.TracingMiddleware(app)

    def test_tracing_enabled(self):
        self.assertTrue(self.middleware._tracing_enabled)

    @mock.patch('opentelemetry.context.attach')
    @mock.patch('opentelemetry.trace.set_span_in_context')
    def test_process_request_creates_span(self, mock_set_span, mock_attach):
        mock_attach.return_value = mock.MagicMock()
        mock_set_span.return_value = mock.MagicMock()

        req = webob.Request.blank('/v2/images')
        req.method = 'GET'
        result = self.middleware.process_request(req)

        self.assertIsNone(result)
        self.mock_tracer.start_span.assert_called_once()
        call_args = self.mock_tracer.start_span.call_args
        self.assertEqual('HTTP GET /v2/images', call_args[0][0])
        self.assertIn('otel.span', req.environ)
        self.assertIn('otel.token', req.environ)

    @mock.patch('opentelemetry.context.attach')
    @mock.patch('opentelemetry.trace.set_span_in_context')
    def test_process_request_sets_http_attributes(self, mock_set_span,
                                                  mock_attach):
        mock_attach.return_value = mock.MagicMock()
        mock_set_span.return_value = mock.MagicMock()

        req = webob.Request.blank('/v2/images')
        req.method = 'POST'
        req.user_agent = 'python-glanceclient'
        self.middleware.process_request(req)

        # Verify span attributes were set
        calls = self.mock_span.set_attribute.call_args_list
        attrs = {c[0][0]: c[0][1] for c in calls}
        self.assertEqual('POST', attrs['http.method'])
        self.assertIn('http.url', attrs)
        self.assertEqual('/v2/images', attrs['http.route'])
        self.assertEqual('python-glanceclient', attrs['http.user_agent'])

    @mock.patch('opentelemetry.context.attach')
    @mock.patch('opentelemetry.trace.set_span_in_context')
    def test_process_request_sets_openstack_attributes(self, mock_set_span,
                                                       mock_attach):
        mock_attach.return_value = mock.MagicMock()
        mock_set_span.return_value = mock.MagicMock()

        req = webob.Request.blank('/v2/images')
        req.headers['X-Openstack-Request-ID'] = 'req-abc-123'
        req.headers['X-Project-Id'] = 'project-456'
        req.headers['X-User-Id'] = 'user-789'
        self.middleware.process_request(req)

        calls = self.mock_span.set_attribute.call_args_list
        attrs = {c[0][0]: c[0][1] for c in calls}
        self.assertEqual('req-abc-123', attrs['openstack.request_id'])
        self.assertEqual('project-456', attrs['openstack.project_id'])
        self.assertEqual('user-789', attrs['openstack.user_id'])

    @mock.patch('opentelemetry.context.attach')
    @mock.patch('opentelemetry.trace.set_span_in_context')
    def test_process_request_extracts_traceparent(self, mock_set_span,
                                                  mock_attach):
        mock_attach.return_value = mock.MagicMock()
        mock_set_span.return_value = mock.MagicMock()

        req = webob.Request.blank('/v2/images')
        traceparent = '00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01'
        req.headers['traceparent'] = traceparent
        self.middleware.process_request(req)

        # Verify propagator.extract was called with the traceparent
        extract_call = self.mock_propagator.extract.call_args
        carrier = extract_call[1]['carrier']
        self.assertEqual(traceparent, carrier['traceparent'])

    @mock.patch('opentelemetry.context.detach')
    def test_process_response_sets_status_code(self, mock_detach):
        req = webob.Request.blank('/v2/images')
        token = mock.MagicMock()
        req.environ['otel.span'] = self.mock_span
        req.environ['otel.token'] = token

        resp = webob.Response(status=200)
        resp.request = req

        self.mock_propagator.inject.return_value = None

        result = self.middleware.process_response(resp)

        self.mock_span.set_attribute.assert_any_call('http.status_code', 200)
        self.mock_span.end.assert_called_once()
        mock_detach.assert_called_once_with(token)
        self.assertEqual(resp, result)

    @mock.patch('opentelemetry.context.detach')
    def test_process_response_error_status(self, mock_detach):
        from opentelemetry.trace import StatusCode

        req = webob.Request.blank('/v2/images')
        req.environ['otel.span'] = self.mock_span
        req.environ['otel.token'] = mock.MagicMock()

        resp = webob.Response(status=500)
        resp.request = req

        self.mock_propagator.inject.return_value = None

        self.middleware.process_response(resp)

        self.mock_span.set_status.assert_called_once_with(
            StatusCode.ERROR, 'HTTP 500')

    @mock.patch('opentelemetry.context.detach')
    def test_process_response_no_error_for_4xx(self, mock_detach):
        req = webob.Request.blank('/v2/images')
        req.environ['otel.span'] = self.mock_span
        req.environ['otel.token'] = mock.MagicMock()

        resp = webob.Response(status=404)
        resp.request = req

        self.mock_propagator.inject.return_value = None

        self.middleware.process_response(resp)

        self.mock_span.set_status.assert_not_called()

    @mock.patch('opentelemetry.context.detach')
    def test_process_response_injects_traceparent(self, mock_detach):
        req = webob.Request.blank('/v2/images')
        req.environ['otel.span'] = self.mock_span
        req.environ['otel.token'] = mock.MagicMock()

        resp = webob.Response(status=200)
        resp.request = req

        def inject_side_effect(carrier):
            carrier['traceparent'] = '00-trace-span-01'

        self.mock_propagator.inject.side_effect = inject_side_effect

        result = self.middleware.process_response(resp)

        self.assertEqual('00-trace-span-01', result.headers.get('traceparent'))

    def test_process_response_no_span_in_environ(self):
        req = webob.Request.blank('/v2/images')
        resp = webob.Response(status=200)
        resp.request = req

        # Should not raise even without span
        result = self.middleware.process_response(resp)
        self.assertEqual(resp, result)
