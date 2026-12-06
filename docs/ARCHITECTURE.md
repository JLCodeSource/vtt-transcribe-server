# Architecture

How the three vtt repositories build and publish, and how the server runs on the AWS box. The diagrams are Mermaid
(GitHub renders them). The details behind the deployment are in [AWS_EDGE.md](AWS_EDGE.md).

## The three repositories

| Repository | What it is | Published as |
| --- | --- | --- |
| [vtt-transcribe](https://github.com/JLCodeSource/vtt-transcribe) | The core: transcription, translation and speaker identification, as a Python library and CLI | PyPI `vtt-transcribe`; Docker Hub and GHCR `vtt-transcribe` images |
| vtt-transcribe-server (this repo) | FastAPI server with its own Svelte web UI, accounts, job queue, retention and email; depends on the core from PyPI | PyPI `vtt-transcribe-server`; GHCR `vtt-transcribe-server` images |
| [vtt-transcribe-web](https://github.com/JLCodeSource/vtt-transcribe-web) | A standalone static web app that transcribes in the browser; it talks to no server | GitHub Pages; GHCR `vtt-transcribe-web:edge` |

## Builds and publishing

Every push to `main` builds `edge` images; a version tag (`v*`) builds a release. PyPI publishing goes through TestPyPI
first and waits for a reviewer's approval in the `testpypi` and `pypi` environments.

```mermaid
flowchart LR
  subgraph core["vtt-transcribe (core)"]
    coreMain["push to main"]
    coreTag["tag v*"]
  end
  subgraph server["vtt-transcribe-server"]
    srvMain["push to main"]
    srvTag["tag v*"]
  end
  subgraph web["vtt-transcribe-web"]
    webMain["push to main"]
  end

  coreMain -->|docker-edge.yml| coreEdge["GHCR vtt-transcribe:edge, :edge-local"]
  coreTag -->|release.yml / publish.yml| corePyPI["PyPI vtt-transcribe"]
  coreTag -->|docker-publish.yml| coreRel["Docker Hub and GHCR vtt-transcribe:X.Y.Z"]

  corePyPI -. "dependency vtt-transcribe[sherpa]" .-> srvMain
  srvMain -->|edge.yml| srvEdge["GHCR vtt-transcribe-server:edge, :edge-local"]
  srvTag -->|"release.yml (TestPyPI, then approval)"| srvPyPI["PyPI vtt-transcribe-server"]
  srvTag -->|release.yml| srvRel["GHCR vtt-transcribe-server:X.Y.Z, :X.Y.Z-local"]
  srvTag -->|release.yml| ghRel["GitHub release"]

  webMain -->|pages.yml| pages["GitHub Pages (static app)"]
  webMain -->|edge.yml| webEdge["GHCR vtt-transcribe-web:edge"]

  srvEdge ==>|"pulled every 5 min"| box["AWS box: edge"]
  srvRel ==>|"tag pinned in prod-release.env"| boxProd["AWS box: production"]
```

The `-local` server images carry the local transcription model; the plain ones use the OpenAI engine only. The box runs
`-local` images. The server's web UI is built into its image; vtt-transcribe-web is a separate app and is not on the box.

## The AWS box at runtime

One t3.small (2 GB RAM, 2 GB swap) in eu-west-2 runs two Docker Compose projects behind one Caddy. No user data lives on
its root disk: production's uploads are in the S3 media bucket and its database on its own EBS volume. Everything here is
in `deploy/aws-test/` and applied by OpenTofu (`tofu/`) and `deploy.sh`, never by hand.

```mermaid
flowchart TB
  user(["Browser / API client"])
  cf["Cloudflare DNS<br/>vtt-transcribe.co.uk, www, edge<br/>(A records, DNS only)"]
  user --> cf --> eip["Elastic IP"]

  subgraph aws["AWS eu-west-2"]
    eip --> sg["Security group<br/>80/443 open, 22 from the operator's address only"]
    subgraph ec2["EC2 t3.small (ufw, fail2ban, unattended upgrades)"]
      caddy["Caddy 2.8.4<br/>Let's Encrypt, HSTS<br/>maintenance switch: 503 except /health"]
      subgraph edgeProj["compose project vtt-edge (test data)"]
        edgeSrv["server :edge-local<br/>SQLite, 600 MB, tiny model"]
        mailpit["Mailpit (loopback only)"]
      end
      subgraph prodProj["compose project vtt-prod (real data)"]
        prodSrv["server :X.Y.Z-local<br/>1100 MB, base model<br/>cache only in vtt-prod_jobs"]
        pg[("PostgreSQL 16.9")]
      end
      timers["systemd timers<br/>update every 5 min (one at a time)<br/>backup nightly 03:30 UTC<br/>monitor every 5 min"]
      guard["IMDS guard (DOCKER-USER)<br/>only the prod server reaches the role"]
    end
    ebs[("EBS gp3 data volume, encrypted<br/>/srv/vtt-pgdata: PostgreSQL's data")]
    s3m[("S3 media bucket<br/>versioned, noncurrent kept 7 days<br/>box role: get/put/delete users/*")]
    sg --> caddy
    caddy -->|edge.vtt-transcribe.co.uk| edgeSrv
    caddy -->|"vtt-transcribe.co.uk (www redirects)"| prodSrv
    edgeSrv --> mailpit
    prodSrv --> pg
    pg --- ebs
    prodSrv -->|"uploads (instance role)"| s3m
    guard -.- prodSrv

    s3b[("S3 backups bucket<br/>versioned, 30-day expiry<br/>box role: put/get/list, no delete")]
    dlm["DLM: daily EBS snapshots, 7 kept<br/>root and data volumes"]
    cw["CloudWatch metrics and alarms<br/>disk, heartbeat, update, backup age"]
    sns["SNS email alerts"]
    budget["AWS Budget: USD 25/month"]
    state[("S3 OpenTofu state<br/>versioned, encrypted, locked")]
  end

  subgraph useast["AWS us-east-1"]
    r53["Route 53 health checks<br/>edge and production /health"]
    sns2["SNS email alerts"]
  end

  timers -->|"pg_dump (no media)"| s3b
  timers -->|metrics| cw
  dlm -.-> ec2
  dlm -.-> ebs
  cw --> sns
  budget --> sns
  r53 -->|alarms| sns2
  r53 -.->|HTTPS| cf
  smtp["SMTP relay (the operator's choice)"]
  prodSrv -->|"sign-up and job emails"| smtp
```

## How a change reaches the box

```mermaid
sequenceDiagram
  autonumber
  actor Dev as Developer
  participant GH as GitHub (main)
  participant CI as GitHub Actions
  participant GHCR as GHCR
  participant Host as AWS box (update.sh)

  Dev->>GH: PR merged to main
  GH->>CI: edge.yml
  CI->>GHCR: vtt-transcribe-server:edge, :edge-local
  loop every 5 minutes
    Host->>GHCR: pull :edge-local
    Host->>Host: recreate edge only if the image changed
    Host->>GH: read prod-release.env from main
    Host->>GHCR: pull that release tag (must be X.Y.Z-local)
    Host->>Host: recreate production only if the tag changed
  end
  Dev->>GH: tag vX.Y.Z
  GH->>CI: release.yml
  CI->>GHCR: X.Y.Z, X.Y.Z-local
  Dev->>GH: PR bumps prod-release.env to X.Y.Z-local
  Note over Host: the next run upgrades production, and reverting that PR rolls back
```

Changes to the box itself (firewall, Caddy, compose files, timers) ship with `deploy/aws-test/deploy.sh`. Changes to AWS
resources (security group, buckets, alarms, DNS) go through `deploy/aws-test/tofu/tofu.sh plan`, reviewed, then `apply`.
