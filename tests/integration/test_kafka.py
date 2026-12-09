"""Kafka: broker reachable, RunCloud topics exist, a message can be produced and consumed."""

from __future__ import annotations

import time
import uuid

import pytest
from confluent_kafka import Consumer, Producer
from confluent_kafka.admin import AdminClient, NewTopic
from runcloud_contracts import EventEnvelope, Topic


@pytest.fixture(scope="module")
def admin(kafka_bootstrap: str) -> AdminClient:
    return AdminClient({"bootstrap.servers": kafka_bootstrap})


def test_broker_is_available(admin: AdminClient) -> None:
    metadata = admin.list_topics(timeout=10)

    assert len(metadata.brokers) == 1


def test_runcloud_topics_exist(admin: AdminClient) -> None:
    topics = admin.list_topics(timeout=10).topics

    for topic in Topic:
        assert topic.value in topics, f"missing topic {topic.value}"
        assert len(topics[topic.value].partitions) == 3


@pytest.fixture
def temporary_topic(admin: AdminClient) -> str:
    # A throwaway topic, so the test never writes into the real RunCloud topics.
    name = f"runcloud.it-{uuid.uuid4().hex[:12]}"
    admin.create_topics([NewTopic(name, num_partitions=1, replication_factor=1)])[name].result(timeout=15)
    yield name
    admin.delete_topics([name])[name].result(timeout=15)


def test_publish_and_consume_message(kafka_bootstrap: str, temporary_topic: str) -> None:
    event = EventEnvelope(
        event_type="test.message_published",
        schema_version=1,
        producer="integration-tests",
        correlation_id=uuid.uuid4().hex,
        payload={"hello": "runcloud"},
    )

    producer = Producer({"bootstrap.servers": kafka_bootstrap, "enable.idempotence": True})
    producer.produce(temporary_topic, key=b"test", value=event.to_json_bytes())
    assert producer.flush(15) == 0, "message was not delivered"

    consumer = Consumer(
        {
            "bootstrap.servers": kafka_bootstrap,
            "group.id": f"integration-tests-{uuid.uuid4().hex[:8]}",
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
    )
    consumer.subscribe([temporary_topic])
    received = None
    deadline = time.monotonic() + 30
    try:
        while received is None and time.monotonic() < deadline:
            message = consumer.poll(1.0)
            if message is None:
                continue
            assert message.error() is None, message.error()
            received = EventEnvelope.from_json_bytes(message.value())
    finally:
        consumer.close()

    assert received == event
