# Kubernetes Secrets — Lecture Demo

A step-by-step progression from plain env vars to production-grade secret management with HashiCorp Vault — all running locally via minikube + Vault deployed inside Kubernetes.

## Prerequisites

- [minikube](https://minikube.sigs.k8s.io/)
- [kubectl](https://kubernetes.io/docs/tasks/tools/)
- [helm](https://helm.sh/)
- [docker](https://docs.docker.com/get-docker/)

---

## Setup

### 1. Start minikube

The extra flags configure the API server issuer to match what Vault expects when validating pod service account tokens:

```bash
minikube start --kubernetes-version=v1.35
```

### 2. Create namespace

```bash
alias k="kubectl"
k create namespace secrets-leaker
alias ks="kubectl -n secrets-leaker"
```

### 3. Build the demo image into minikube (steps 1–4)

```bash
eval $(minikube docker-env)
docker build -t demo-app:latest ./app
```

This builds the image directly inside minikube's Docker daemon.
Pods use `imagePullPolicy: Never` so no registry is needed for steps 1–4.

---

## Step 1 — Env Vars

Secrets hardcoded directly in the pod spec. The simplest approach — and the most dangerous.

```bash
k apply -f 01-env-vars/pod.yaml
ks logs -f demo-env
```

Show that values are visible in plain text:

```bash
ks get pod demo-env -o yaml
```

**Key point:** Anyone with `k get pod` access can read these values. Never put real secrets here.

Cleanup:
```bash
ks delete pod demo-env
```

---

## Step 2 — Volumes

Mount a ConfigMap as a file tree inside the pod. The app reads `/mnt/secrets/mySecret`.

```bash
k apply -f 02-volumes/configmap.yaml
k apply -f 02-volumes/pod.yaml
ks logs -f demo-volume
```

Inspect the mounted file directly:

```bash
ks exec demo-volume -- sh -c "cat /mnt/secrets/mySecret"
```

**Key point:** Volumes project data as files. The mechanism is the same whether the source is a ConfigMap, a Secret, or a CSI driver — only the `volumes:` block changes.

Cleanup:
```bash
ks delete pod demo-volume
ks delete configmap file-config
```

---

## Step 3 — ConfigMap

Same ConfigMap concept, but injected as environment variables via `envFrom`.

```bash
ks apply -f 03-configmap/configmap.yaml
ks apply -f 03-configmap/pod.yaml
ks logs -f demo-configmap
```

Show the ConfigMap in plain text:

```bash
ks get configmap app-config -o yaml
```

**Key point:** ConfigMap data is stored unencrypted and readable by anyone who can list ConfigMaps. Fine for non-sensitive config — not for passwords.

Cleanup:
```bash
ks delete pod demo-configmap
ks delete configmap app-config
```

---

## Step 4 — Plain Kubernetes Secrets

Kubernetes Secret for the sensitive value. The pod reads it both as an env var and as a mounted file.

```bash
ks apply -f 04-secrets/secret.yaml
ks apply -f 04-secrets/pod.yaml
ks logs -f demo-secret
```

Inspect the Secret — show the base64 encoding:

```bash
ks get secret app-secret -o yaml
```

Decode it live:

```bash
ks get secret app-secret \
  -o jsonpath='{.data.DB_PASSWORD}' | base64 -d
```

Show the mounted file:

```bash
ks exec demo-secret -- sh -c "cat /mnt/secrets/DB_PASSWORD"
```

**Key point:** Kubernetes Secrets are base64-encoded, not encrypted. Any user who can `k get secret` can decode them. They provide separation of concern but not true security without etcd encryption or an external secret manager.

Cleanup:
```bash
ks delete pod demo-secret
ks delete secret app-secret
```

---

## Configure DockerHub

Steps 5–7 pull the demo image from Docker Hub. Create the pull secret:

```bash
eval $(minikube docker-env --unset)
ks create secret docker-registry dockerhub-creds \
  --docker-server="https://index.docker.io/v1/" \
  --docker-username="username" \
  --docker-password="password_or_token" \
  --dry-run=client -o yaml | k apply -f -
```

---

## Step 5 — Install Vault + CSI Driver
https://developer.hashicorp.com/vault/tutorials/kubernetes-introduction/kubernetes-secret-store-driver
Deploy HashiCorp Vault in **dev mode** inside Kubernetes. Dev mode uses an in-memory backend with a root token of `root` — suitable for demos, not for production.

Install Vault with the Vault CSI provider bundled:

```bash
helm repo add hashicorp https://helm.releases.hashicorp.com
helm repo update hashicorp

helm install vault hashicorp/vault \
  --set "server.dev.enabled=true" \
  --set "injector.enabled=false" \
  --set "csi.enabled=true"

k wait pod/vault-0 --for=condition=Ready --timeout=90s
```
```sh
k port-forward svc/vault 8200:8200
```

https://hub.docker.com/r/hashicorp/vault#running-vault-in-server-mode-for-development
```sh
$ docker run --cap-add=IPC_LOCK -e 'VAULT_LOCAL_CONFIG={"storage": {"file": {"path": "/vault/file"}}, "listener": [{"tcp": { "address": "0.0.0.0:8200", "tls_disable": true}}], "default_lease_ttl": "168h", "max_lease_ttl": "720h", "ui": true}' -p 8200:8200 hashicorp/vault server
```


Install the Secrets Store CSI driver framework (the Vault CSI provider above plugs into this):
https://secrets-store-csi-driver.sigs.k8s.io/concepts.html#provider-for-the-secrets-store-csi-driver
```bash
helm repo add secrets-store-csi-driver https://kubernetes-sigs.github.io/secrets-store-csi-driver/charts
helm install csi secrets-store-csi-driver/secrets-store-csi-driver --namespace kube-system
```

### Configure Vault

Exec into `vault-0`. Because Vault runs **inside** the cluster, it automatically uses its own pod's service account to validate incoming pod JWTs — no `token_reviewer_jwt` required:

```bash
k exec -it vault-0 -- sh
```

Run the following inside the shell:

```sh
# Enable KV v2 and write the demo secret
vault secrets enable -path=secret kv-v2
vault kv put secret/mySecret username=admin password=s3cr3t
vault kv get secret/mySecret

# Read policy
vault policy write demo-policy - <<'EOF'
path "secret/data/mySecret" {
  capabilities = ["read"]
}
EOF

# Kubernetes auth
# $KUBERNETES_PORT_443_TCP_ADDR is the cluster API server ClusterIP — injected into every pod
vault auth enable kubernetes
vault write auth/kubernetes/config \
  kubernetes_host="https://$KUBERNETES_PORT_443_TCP_ADDR:443"

# Role bound to the default SA in secrets-leaker (used by both CSI and Kubernetes auth)
vault write auth/kubernetes/role/demo-role \
  bound_service_account_names=default \
  bound_service_account_namespaces=secrets-leaker \
  policies=demo-policy \
  ttl=24h

# Create a token for ESO — copy the printed value
vault token create -policy=demo-policy -field=token

exit
```

Store the ESO token as a Kubernetes Secret (replace `<token>` with the value printed above):

```bash
ks create secret generic vault-token \
  --from-literal=token="$(printf '%s' '<vault-token>')" \
  --dry-run=client -o yaml | k apply -f -
```

---

## Step 6 — CSI Driver + Vault

The Vault CSI provider fetches secrets at pod mount time using the pod's Kubernetes service account. No credentials are stored in the pod spec.

Apply the manifests:

```bash
k apply -f 06-vault-csi/secret_provider_class.yaml
k apply -f 06-vault-csi/deployment.yaml
```

Watch the pod come up:

```bash
ks get pods -w
ks logs -f -l app=demo-app
```

Verify the mounted secret file:

```bash
ks exec deploy/demo-app -- sh -c "cat /mnt/secrets/mySecret"
```

```bash
k exec vault-0 -- vault kv put secret/mySecret username=admin password=rotated!

ks rollout restart deploy/demo-app
ks exec deploy/demo-app -- sh -c "cat /mnt/secrets/mySecret"
```

**Key point:** The pod authenticates to Vault using its own service account token. No static credentials anywhere.

Cleanup:
```bash
ks delete -f 06-vault-csi/deployment.yaml
ks delete -f 06-vault-csi/secret_provider_class.yaml
```

---

## Step 7 — External Secrets Operator + Vault
https://external-secrets.io/latest/
ESO polls Vault on a schedule and syncs secrets into native Kubernetes Secrets. Auth uses a pre-created Vault token stored as a Kubernetes Secret.

Install ESO:

```bash
helm repo add external-secrets https://charts.external-secrets.io
helm repo update external-secrets

helm install external-secrets \
  external-secrets/external-secrets \
  -n external-secrets \
  --create-namespace \
  --set installCRDs=true
```

Apply the manifests:

```bash
ks create -f 07-vault-eso/secret_store.yaml
ks create -f 07-vault-eso/external_secret.yaml
```

Check the SecretStore status:

```bash
ks get secretstore vault-backend
ks describe secretstore vault-backend
```

Check the synced secret:

```bash
ks get secret synced-vault-secret-eso -o yaml
ks get secret synced-vault-secret-eso \
  -o jsonpath='{.data.password}' | base64 -d
```

Rotate in Vault and watch ESO re-sync (within `refreshInterval: 30s`):

```bash
k exec vault-0 -- vault kv put secret/mySecret username=admin password=eso-rotated!
# wait 30s
ks get secret synced-vault-secret-eso \
  -o jsonpath='{.data.password}' | base64 -d
```
