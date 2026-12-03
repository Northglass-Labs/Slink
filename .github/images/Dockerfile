# The images the workflows and the Kubernetes manifests run where Dependabot
# cannot read them: Trivy and BuildKit (the release and the daily audit), the
# release's own registry (a service there), Helm (CI's chart check) and
# PostgreSQL (CI's service and deploy/k8s, and Compose, held to the same by a
# test). Nothing builds this file. Dependabot's docker entry for this
# directory proposes each new tag and digest; a test
# (backend/tests/test_workflows.py) fails that pull request until every
# workflow and manifest names the same, which a person moves after review
# (docs/DELIVERY.md, "Images the workflows run").
FROM aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36 AS trivy
FROM moby/buildkit:v0.35.1@sha256:baf6138eb8c37644800c7c913fba051e840ebb9ba13eaf92d92ef9a1712d0b4c AS buildkit
FROM registry:3@sha256:82f6ff4a7f982960c8aa51617fea3aabc485df6e55cce80d22deb1de36f1bc3c AS registry
FROM alpine/helm:3.17.3@sha256:d899e6316789fec04ee95300a18e454b7942539cbb3d89bde3e0655d6ca2e895 AS helm
FROM postgres:16-alpine@sha256:57c72fd2a128e416c7fcc499958864df5301e940bca0a56f58fddf30ffc07777 AS postgres
