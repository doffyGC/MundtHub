#!/bin/sh
# Roda uma única vez, na criação do volume. Papéis são objetos do cluster, não do
# banco, por isso ficam aqui e não nas migrations.
#
#   mundthub_app     API comum. Sujeito a RLS: só enxerga a empresa de app.company_id.
#   mundthub_system  Jobs entre empresas (âncora diária do hash, login antes de saber
#                    a empresa). BYPASSRLS, então nunca deve atender request de usuário.
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE ROLE mundthub_app    LOGIN PASSWORD '${MUNDTHUB_APP_PASSWORD}'    NOBYPASSRLS;
CREATE ROLE mundthub_system LOGIN PASSWORD '${MUNDTHUB_SYSTEM_PASSWORD}' BYPASSRLS;
CREATE DATABASE mundthub_test OWNER ${POSTGRES_USER};
SQL
