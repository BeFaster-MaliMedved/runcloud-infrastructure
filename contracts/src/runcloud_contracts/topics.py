"""Kafka topic names. Keep in sync with kafka/topics.txt (verified by tests)."""

from enum import StrEnum


class Topic(StrEnum):
    ACTIVITIES = "runcloud.activities"
    TRAINING_PLANS = "runcloud.training-plans"
    WORKOUTS = "runcloud.workouts"
    SYNC = "runcloud.sync"
