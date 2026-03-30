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

from glance.common import tracing
from glance.tests import utils as test_utils

CONF = cfg.CONF


class TestTracingConfig(test_utils.BaseTestCase):
    def setUp(self):
        super(TestTracingConfig, self).setUp()
        tracing.register_opts(CONF)

    def test_default_config_values(self):
        self.assertFalse(CONF.tracing.enabled)
        self.assertEqual('http://localhost:4318', CONF.tracing.otlp_endpoint)
        self.assertEqual('http/protobuf', CONF.tracing.otlp_protocol)
        self.assertEqual('glance-api', CONF.tracing.service_name)
        self.assertEqual(1.0, CONF.tracing.sampling_rate)
        self.assertFalse(CONF.tracing.trace_sqlalchemy)
        self.assertTrue(CONF.tracing.insecure)

    def test_tracing_opts_registered(self):
        self.assertIn('tracing', CONF)

    def test_otlp_protocol_choices(self):
        self.config(otlp_protocol='http/protobuf', group='tracing')
        self.assertEqual('http/protobuf', CONF.tracing.otlp_protocol)

        self.config(otlp_protocol='grpc', group='tracing')
        self.assertEqual('grpc', CONF.tracing.otlp_protocol)


class TestInitTracing(test_utils.BaseTestCase):
    def setUp(self):
        super(TestInitTracing, self).setUp()
        tracing.register_opts(CONF)
        tracing._TRACER_PROVIDER = None

    def tearDown(self):
        tracing._TRACER_PROVIDER = None
        super(TestInitTracing, self).tearDown()

    def test_init_tracing_disabled(self):
        self.config(enabled=False, group='tracing')
        tracing.init_tracing()
        self.assertIsNone(tracing._TRACER_PROVIDER)

    @mock.patch('glance.common.tracing._instrument_sqlalchemy')
    @mock.patch('glance.common.tracing._create_exporter')
    def test_init_tracing_enabled(self, mock_create_exporter,
                                  mock_instrument_sqla):
        mock_exporter = mock.MagicMock()
        mock_create_exporter.return_value = mock_exporter

        self.config(enabled=True, group='tracing')
        self.config(otlp_endpoint='http://tempo:4318', group='tracing')
        self.config(service_name='test-glance', group='tracing')
        self.config(sampling_rate=0.5, group='tracing')

        tracing.init_tracing()

        self.assertIsNotNone(tracing._TRACER_PROVIDER)
        mock_create_exporter.assert_called_once()
        # SQLAlchemy instrumentation should not be called (disabled by default)
        mock_instrument_sqla.assert_not_called()

    @mock.patch('glance.common.tracing._instrument_sqlalchemy')
    @mock.patch('glance.common.tracing._create_exporter')
    def test_init_tracing_sampling_rate(
            self, mock_create_exporter, mock_instrument_sqla):
        mock_create_exporter.return_value = mock.MagicMock()

        self.config(enabled=True, group='tracing')
        self.config(sampling_rate=0.25, group='tracing')

        tracing.init_tracing()

        self.assertIsNotNone(tracing._TRACER_PROVIDER)

    @mock.patch('glance.common.tracing._instrument_sqlalchemy')
    @mock.patch('glance.common.tracing._create_exporter')
    def test_init_tracing_sqlalchemy_enabled(self, mock_create_exporter,
                                             mock_instrument_sqla):
        mock_create_exporter.return_value = mock.MagicMock()

        self.config(enabled=True, group='tracing')
        self.config(trace_sqlalchemy=True, group='tracing')

        tracing.init_tracing()

        mock_instrument_sqla.assert_called_once()

    @mock.patch('glance.common.tracing._create_exporter')
    def test_init_tracing_exporter_none_aborts(self, mock_create_exporter):
        mock_create_exporter.return_value = None

        self.config(enabled=True, group='tracing')

        tracing.init_tracing()

        # Should return early without setting provider
        self.assertIsNone(tracing._TRACER_PROVIDER)


class TestCreateExporter(test_utils.BaseTestCase):
    def setUp(self):
        super(TestCreateExporter, self).setUp()
        tracing.register_opts(CONF)

    @mock.patch('opentelemetry.exporter.otlp.proto.http.trace_exporter'
                '.OTLPSpanExporter')
    def test_create_http_exporter(self, mock_exporter_cls):
        self.config(enabled=True, group='tracing')
        self.config(otlp_protocol='http/protobuf', group='tracing')
        self.config(otlp_endpoint='http://tempo:4318', group='tracing')
        self.config(insecure=True, group='tracing')

        exporter = tracing._create_exporter()

        mock_exporter_cls.assert_called_once_with(
            endpoint='http://tempo:4318/v1/traces',
            insecure=True,
        )
        self.assertIsNotNone(exporter)


class TestShutdownTracing(test_utils.BaseTestCase):
    def setUp(self):
        super(TestShutdownTracing, self).setUp()
        tracing.register_opts(CONF)
        tracing._TRACER_PROVIDER = None

    def tearDown(self):
        tracing._TRACER_PROVIDER = None
        super(TestShutdownTracing, self).tearDown()

    def test_shutdown_when_not_initialized(self):
        tracing._TRACER_PROVIDER = None
        tracing.shutdown_tracing()
        self.assertIsNone(tracing._TRACER_PROVIDER)

    def test_shutdown_when_initialized(self):
        mock_provider = mock.MagicMock()
        tracing._TRACER_PROVIDER = mock_provider

        tracing.shutdown_tracing()

        mock_provider.shutdown.assert_called_once()
        self.assertIsNone(tracing._TRACER_PROVIDER)
