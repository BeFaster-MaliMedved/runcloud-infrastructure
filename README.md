# runcloud-infrastructure

Part of **RunCloud – AI Running Coach**. Shared infrastructure, deployment and contracts.

## Responsibilities
- **Azure (Terraform):** AKS, ACR, PostgreSQL Flexible Server (one database per service), Key Vault
- **Kafka:** Strimzi operator, cluster and topic definitions
- **Kong:** API gateway routes and plugins (JWT, CORS, rate limiting)
- **Event contracts:** JSON Schemas for all Kafka events (single source of truth)
- **Reusable GitHub Actions workflows** used by the service repositories
- **Local development:** docker-compose for the whole stack

## Structure
```
terraform/
├── modules/          # reusable Terraform modules
└── envs/{dev,prod}/  # environment configurations
k8s/
├── namespaces/
├── kafka/            # Strimzi + topics
├── kong/             # Kong Ingress Controller + plugins
└── observability/    # Prometheus / Grafana (optional)
contracts/events/     # Kafka event JSON Schemas
local/                # docker-compose for local development
.github/workflows/    # reusable CI/CD workflows
```

## Repositories
| Repository | Purpose |
|---|---|
| runcloud-user-service | Auth, JWT, profiles |
| runcloud-activity-service | Running activities |
| runcloud-training-service | Training plans, workouts |
| runcloud-coach-service | AI coaching |
| runcloud-progress-service | Statistics, records |
| runcloud-frontend | Web client |
| runcloud-infrastructure | This repository |

## Kafka topics
| Topic | Producer | Consumers |
|---|---|---|
| user.events | user | training, coach, progress |
| activity.events | activity | training, coach, progress |
| training.events | training | coach, progress |
| coach.events | coach | training |
| progress.events | progress | coach |

## Status
Project structure only – implementation pending.
