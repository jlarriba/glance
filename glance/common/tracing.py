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

"""OpenTelemetry tracing configuration and initialization for Glance."""

from oslo_config import cfg
from oslo_log import log as logging

from glance.i18n import _

LOG = logging.getLogger(__name__)

tracing_opts = [
    cfg.BoolOpt('enabled',
                default=False,
                help=_("""
Enable OpenTelemetry distributed tracing.

When enabled, Glance will export trace data via OTLP to a configured
backend such as Grafana Tempo, Jaeger, or any OTLP-compatible collector.
This coexists with osprofiler and does not affect its operation.

Possible values:
    * True
    * False

Related options:
    * [tracing] otlp_endpoint
    * [tracing] service_name

""")),
    cfg.StrOpt('otlp_endpoint',
               default='http://localhost:4318',
               help=_("""
OTLP exporter endpoint URL.

The URL of the OpenTelemetry collector or tracing backend that accepts
OTLP data. For Grafana Tempo, this is typically the Tempo distributor's
OTLP HTTP endpoint.

For HTTP/protobuf protocol, traces are sent to
``<endpoint>/v1/traces``.

Possible values:
    * A valid URL (e.g., ``http://tempo:4318``)

Related options:
    * [tracing] otlp_protocol
    * [tracing] insecure

""")),
    cfg.StrOpt('otlp_protocol',
               default='http/protobuf',
               choices=['http/protobuf', 'grpc'],
               help=_("""
OTLP transport protocol.

The protocol used to export trace data to the OTLP endpoint.

Possible values:
    * ``http/protobuf`` - OTLP over HTTP with Protocol Buffers
    * ``grpc`` - OTLP over gRPC

Related options:
    * [tracing] otlp_endpoint

""")),
    cfg.StrOpt('service_name',
               default='glance-api',
               help=_("""
OpenTelemetry service name.

The service name reported in trace data. This identifies the Glance
service in the tracing backend UI.

Possible values:
    * Any string identifier (e.g., ``glance-api``,
      ``glance-api-region1``)

Related options:
    * None

""")),
    cfg.FloatOpt('sampling_rate',
                 default=1.0,
                 min=0.0,
                 max=1.0,
                 help=_("""
Trace sampling rate.

The probability that a trace will be sampled, as a float between 0.0
and 1.0. A value of 1.0 means all traces are sampled; 0.0 means none.

Possible values:
    * A float between 0.0 and 1.0

Related options:
    * None

""")),
    cfg.BoolOpt('trace_sqlalchemy',
                default=False,
                help=_("""
Enable SQLAlchemy query tracing.

When enabled, SQL queries executed through SQLAlchemy will be captured
as child spans in the trace. This adds overhead and may expose query
details in the tracing backend.

Possible values:
    * True
    * False

Related options:
    * None

""")),
    cfg.BoolOpt('insecure',
                default=True,
                help=_("""
Disable TLS verification for the OTLP endpoint.

When True, TLS certificate verification is skipped when connecting
to the OTLP endpoint. Set to False in production environments with
proper TLS certificates.

Possible values:
    * True
    * False

Related options:
    * [tracing] otlp_endpoint

""")),
]

CONF = cfg.CONF
tracing_group = cfg.OptGroup('tracing', title='OpenTelemetry Tracing Options')

_TRACER_PROVIDER = None


def register_opts(conf):
    conf.register_group(tracing_group)
    conf.register_opts(tracing_opts, group='tracing')


def init_tracing():
    """Initialize OpenTelemetry tracing if enabled.

    Sets up the TracerProvider, OTLP exporter, and span processor.
    This should be called once during application startup, after
    configuration has been parsed.
    """
    global _TRACER_PROVIDER

    register_opts(CONF)

    if not CONF.tracing.enabled:
        LOG.debug('OpenTelemetry tracing is disabled')
        return

    try:
        from opentelemetry.propagators.composite import CompositePropagator
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.sampling import TraceIdRatioBased
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry import trace
    except ImportError:
        LOG.warning('OpenTelemetry packages are not installed. '
                    'Tracing will be disabled.')
        return

    exporter = _create_exporter()
    if exporter is None:
        return

    resource = Resource.create({
        'service.name': CONF.tracing.service_name,
    })

    sampler = TraceIdRatioBased(CONF.tracing.sampling_rate)

    _TRACER_PROVIDER = TracerProvider(
        resource=resource,
        sampler=sampler,
    )

    _TRACER_PROVIDER.add_span_processor(BatchSpanProcessor(exporter))

    trace.set_tracer_provider(_TRACER_PROVIDER)

    # Set W3C TraceContext + Baggage propagators
    try:
        from opentelemetry.baggage.propagation import (
            W3CBaggagePropagator
        )
        from opentelemetry.propagate import set_global_textmap
        from opentelemetry.trace.propagation import (
            TraceContextTextMapPropagator
        )
        set_global_textmap(CompositePropagator([
            TraceContextTextMapPropagator(),
            W3CBaggagePropagator(),
        ]))
    except ImportError:
        LOG.warning('Could not set up W3C propagators')

    if CONF.tracing.trace_sqlalchemy:
        _instrument_sqlalchemy()

    LOG.info('OpenTelemetry tracing initialized: endpoint=%s, '
             'service=%s, sampling_rate=%s',
             CONF.tracing.otlp_endpoint,
             CONF.tracing.service_name,
             CONF.tracing.sampling_rate)


def _create_exporter():
    """Create the OTLP span exporter based on configuration."""
    protocol = CONF.tracing.otlp_protocol
    endpoint = CONF.tracing.otlp_endpoint
    insecure = CONF.tracing.insecure

    try:
        if protocol == 'http/protobuf':
            from opentelemetry.exporter.otlp.proto.http import (
                trace_exporter as http_exporter
            )
            return http_exporter.OTLPSpanExporter(
                endpoint=endpoint + '/v1/traces',
            )
        else:
            # grpc protocol
            from opentelemetry.exporter.otlp.proto.grpc import (
                trace_exporter as grpc_exporter
            )
            return grpc_exporter.OTLPSpanExporter(
                endpoint=endpoint,
                insecure=insecure,
            )
    except ImportError:
        LOG.warning('OTLP exporter for protocol %s is not installed. '
                    'Tracing will be disabled.', protocol)
        return None


def _instrument_sqlalchemy():
    """Instrument SQLAlchemy if the instrumentation package is available."""
    try:
        from opentelemetry.instrumentation import sqlalchemy as sqla_inst
        sqla_inst.SQLAlchemyInstrumentor().instrument()
        LOG.info('SQLAlchemy instrumentation enabled for tracing')
    except ImportError:
        LOG.warning('opentelemetry-instrumentation-sqlalchemy is not '
                    'installed. SQLAlchemy tracing will be disabled.')


def shutdown_tracing():
    """Shut down the tracer provider, flushing any pending spans."""
    global _TRACER_PROVIDER
    if _TRACER_PROVIDER is not None:
        _TRACER_PROVIDER.shutdown()
        _TRACER_PROVIDER = None
        LOG.info('OpenTelemetry tracing shut down')
