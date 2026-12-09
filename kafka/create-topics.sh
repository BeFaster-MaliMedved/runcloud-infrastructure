#!/bin/bash
# Creates the topics listed in topics.txt if they do not exist yet (idempotent).
# Usage: create-topics.sh <topics-file>   (env: KAFKA_BOOTSTRAP_SERVERS, default kafka:9092)
set -euo pipefail

topics_file="${1:?usage: create-topics.sh <topics-file>}"
bootstrap="${KAFKA_BOOTSTRAP_SERVERS:-kafka:9092}"
kafka_topics=/opt/kafka/bin/kafka-topics.sh

while read -r name partitions _; do
    [[ -z "${name}" || "${name}" == \#* ]] && continue
    "${kafka_topics}" --bootstrap-server "${bootstrap}" --create --if-not-exists \
        --topic "${name}" --partitions "${partitions:-3}" --replication-factor 1
done < "${topics_file}"

echo "Topics on ${bootstrap}:"
"${kafka_topics}" --bootstrap-server "${bootstrap}" --list
