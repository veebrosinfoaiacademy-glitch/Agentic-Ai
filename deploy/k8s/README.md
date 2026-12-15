# Kubernetes

Untested: there was no cluster or `kubectl` where this was written.

```bash
docker build -t your-registry/knowledge-backend:latest backend
docker push your-registry/knowledge-backend:latest

# Secrets are created from your shell, never committed.
kubectl create secret generic knowledge-backend \
  --from-literal=MONGODB_URI="$MONGODB_URI" \
  --from-literal=JWT_SECRET="$JWT_SECRET" \
  --from-literal=GROQ_API_KEY="$GROQ_API_KEY"

kubectl apply -f deploy/k8s/backend.yaml
kubectl port-forward service/knowledge-backend 8000:80
```

Edit the image name and `CORS_ORIGINS` first.
