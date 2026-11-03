# MundtHub
Plataforma modular de gestão de colaboradores — ponto, RH, ausências e auditoria, com detecção de anomalias via IA explicável.

Modelo de dados: [`docs/modelo-de-dados.md`](docs/modelo-de-dados.md).

## Banco local

```bash
docker compose up -d                       # Postgres 16 em localhost:5433 + papéis + banco de teste
cd backend
uv sync
uv run alembic upgrade head                # aplica as migrations em "mundthub"
uv run pytest                              # roda as migrations em "mundthub_test" e testa as invariantes
```
