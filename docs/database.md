# Data Model

The data model for fastdeploy is quite simple. The main
tables are:

1. Users
1. Services
1. Service tokens
1. Deployments
1. Steps

## User

If you want to be able to log in to the web frontend, you need a
user account which get's stored in the User table. There are some
actions you can only do while authenticated as user:

* See services and deployments
* Sync or delete services and get an authentication token for a service (only
  users listed in `SERVICE_TOKEN_ADMIN_USERS`)

## Service

Services are the things that you want to deploy. They are stored in the
Service table. They have a name and a json configuration. The configuration
defines how a service should be deployed.

Services can authenticate themselves with a service token. This token
has an origin to make visible which party used it to authenticate as
a service (for example GitHub). Those tokens can be used to start a
deployment for a service.

For example as a user you can get a service token via the web frontend,
set it's origin to GitHub and then store it in the secrets of a GitHub
project which then runs an GitHub action that uses this token to start
a deployment for this service on push to a particular branch.

## Service Token

Every issued service token is recorded in the ServiceToken table with its
id (`jti`, also contained in the token), service, origin, the user who
obtained it, issue and expiry time and, once revoked, the revocation time.
Only recorded, unrevoked tokens are accepted. Records of tokens that expired
or were revoked more than `SERVICE_TOKEN_RETENTION_DAYS` (default 30) days ago
are deleted whenever a new service token is issued, or explicitly with
`python commands.py purgeservicetokens`.

## Deployment

Deployments are what fastdeploy is all about. They have a service and
a user (which usually created the service token to start the deployment
or started the deployment manually). Deployments store when they were
started and finished.

A deployment has a list of steps that have to be taken to deploy the
service.

### Plan from the last successful deployment

A new deployment takes its planned steps from the service's last successful
deployment. A deployment is successful when it is finished, has at least one
step and every step is in state `success`; a step without a state (a legacy
`NULL`) or in any other state disqualifies it. Deployments of other services
never count. Among the successful ones the latest `started` wins, deployments
without a start come after all started ones, and equal or missing starts go to
the greatest deployment ID (`started desc nulls last, id desc`). Without such
a deployment (the first deployment, or every earlier one is disqualified) the
plan comes from the steps configured for the service, and from a single
`Unknown step` placeholder if none are configured.

The rule lives in the domain model (`Deployment.succeeded_with` and
`Deployment.plan_rank`), which the in-memory repository uses. The SQL
repository evaluates the same rule in one query and loads only the chosen
deployment's steps. A shared case table (`tests/historical_plan_cases.py`)
holds the domain rule, the in-memory repository, SQLite and PostgreSQL to the
same choice.

There is deliberately no stored `success` column as a cache (proposed in issue
#30). It would need a manual schema change with a backfill of every existing
deployment, and every finish path (deploy task, orphan reconciliation, launch
failure) would have to set it in the same transaction, or plans would come from
a stale flag. The single query already answers per service with the existing
`(deployment_id, id)` step index, and loading all historical steps instead
would make the SQL path more expensive.

## Step

A step is a single step in a deployment. It has a name and stores when
it was started and finished. It also has a state and a message which
get's displayed to the user.

If you know about ansible, you can think of steps as ansible tasks and
deployments as ansible playbooks.

## Deployed Service

Some services like `apt upgrade` just get deployed and that's about it.
But sometimes a deployment results in a deployed service which is running
and can be stopped, monitored or backuped. The DeployedService table is
meant for those services and links them to the Deployment they were created by,
but nothing fills it yet.

# ER-Diagram

```mermaid
erDiagram
          USER ||--o{ DEPLOYMENT : starts
          SERVICE ||--o{ DEPLOYMENT : "gets deployed"
          DEPLOYMENT ||--o{ STEP : "consists of"
          DEPLOYMENT ||--|| DEPLOYED-SERVICE : "creates"
          USER ||--o{ SERVICE-TOKEN : obtains
```
