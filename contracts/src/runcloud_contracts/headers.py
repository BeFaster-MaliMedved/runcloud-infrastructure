"""HTTP header names shared across the gateway and services."""

# Set by Kong (correlation-id plugin) or the caller; echoed by every service and copied into
# EventEnvelope.correlation_id for events caused by the request.
REQUEST_ID_HEADER = "X-Request-ID"
