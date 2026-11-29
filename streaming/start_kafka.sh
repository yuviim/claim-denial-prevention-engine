#!/usr/bin/env bash
# Claims Shield — single-node Apache Kafka 4.1.0 (KRaft, no ZooKeeper) inside the Exasol VM (podman).
#
# * container `shield-kafka`, data in volume `shield-kafka-data`, restart=always, heap 512 MB
# * clients on the Mac connect to <VM IP>:9092. The VM IP can change on VM restart and Kafka must
#   advertise the address clients use, so the container is recreated when the IP changes (data kept).
# * topics: claims.submitted (in), claims.scored (decisions), claims.alerts (BLOCK), claims.dlq (rejects)
# * PLAINTEXT, no auth: local single-user demo only. Use SASL/SSL before exposing it on a network.
set -euo pipefail
DEPLOY_DIR="${EXASOL_DEPLOYMENT_DIR:-$HOME/.exasol/personal/deployments/default}"
SSH_PORT="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['connection']['sshPort'])" "$DEPLOY_DIR/deployment.json")"
SSH_OPTS=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -i "$DEPLOY_DIR/local/node_access.pem")
vm() { ssh "${SSH_OPTS[@]}" -p "$SSH_PORT" root@127.0.0.1 "$@"; }

IP="$(vm "ip -4 addr show eth0" | sed -n 's/.*inet \([0-9.]*\)\/.*/\1/p' | head -1)"
[ -n "$IP" ] || { echo "could not determine VM IP" >&2; exit 1; }
CURRENT="$(vm "podman inspect shield-kafka --format '{{index .Config.Labels \"advertised\"}}' 2>/dev/null" || true)"

if [ "$CURRENT" != "$IP" ]; then
  vm "podman rm -f shield-kafka >/dev/null 2>&1 || true"
  vm "podman run -d --name shield-kafka --restart=always --label advertised=$IP -p 9092:9092 \
      -v shield-kafka-data:/var/lib/kafka/data \
      -e KAFKA_NODE_ID=1 -e KAFKA_PROCESS_ROLES=broker,controller \
      -e KAFKA_LISTENERS=PLAINTEXT://:9092,CONTROLLER://:9093 \
      -e KAFKA_ADVERTISED_LISTENERS=PLAINTEXT://$IP:9092 \
      -e KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER \
      -e KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT \
      -e KAFKA_CONTROLLER_QUORUM_VOTERS=1@localhost:9093 \
      -e KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1 -e KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR=1 \
      -e KAFKA_TRANSACTION_STATE_LOG_MIN_ISR=1 -e KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0 \
      -e KAFKA_LOG_DIRS=/var/lib/kafka/data -e KAFKA_LOG_RETENTION_HOURS=168 \
      -e KAFKA_HEAP_OPTS='-Xms512m -Xmx512m' docker.io/apache/kafka:4.1.0 >/dev/null"
  echo "shield-kafka (re)created, advertising $IP:9092"
else
  vm "podman start shield-kafka >/dev/null"
fi

for i in $(seq 1 40); do
  vm "podman exec shield-kafka /opt/kafka/bin/kafka-broker-api-versions.sh --bootstrap-server localhost:9092 >/dev/null 2>&1" && break
  sleep 2
done
for t in claims.submitted claims.scored claims.alerts claims.dlq; do
  vm "podman exec shield-kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --create \
      --if-not-exists --topic $t --partitions 3 --replication-factor 1 >/dev/null"
done
vm "podman exec shield-kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list" | sed 's/^/  topic: /'
echo "bootstrap: $IP:9092"
