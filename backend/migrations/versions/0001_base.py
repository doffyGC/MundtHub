"""Base: extensões, privilégios padrão e funções compartilhadas.

Revision ID: 0001
Revises:
Create Date: 2026-10-30
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

APP_ROLE = "mundthub_app"
SYSTEM_ROLE = "mundthub_system"

# Um comando por item: o asyncpg não aceita vários comandos num único execute.
UPGRADE = [
    # btree_gist: constraints de exclusão misturando uuid (=) e range (&&).
    # cube + earthdistance: distância até a unidade no geofencing.
    # sha256() e gen_random_uuid() já são nativos desde o PG 13; pgcrypto não é necessário.
    "CREATE EXTENSION IF NOT EXISTS btree_gist",
    "CREATE EXTENSION IF NOT EXISTS cube",
    "CREATE EXTENSION IF NOT EXISTS earthdistance",
    f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}, {SYSTEM_ROLE}",
    # Vale para toda tabela criada daqui em diante pelo dono (quem roda as migrations).
    # TRUNCATE fica de fora de propósito.
    f"""
    ALTER DEFAULT PRIVILEGES IN SCHEMA public
        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {APP_ROLE}, {SYSTEM_ROLE}
    """,
    # nullif: depois que um SET LOCAL expira, a variável volta como '' e não como NULL,
    # e ''::uuid quebraria a query em vez de simplesmente não enxergar nada.
    """
    CREATE FUNCTION current_company_id() RETURNS uuid
    LANGUAGE sql STABLE AS $$
        SELECT nullif(current_setting('app.company_id', true), '')::uuid
    $$
    """,
    """
    CREATE FUNCTION enable_tenant_rls(tbl regclass) RETURNS void
    LANGUAGE plpgsql AS $$
    BEGIN
        EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', tbl);
        -- FORCE: sem isso o dono da tabela ignora as policies.
        EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY', tbl);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %s
                 USING (company_id = current_company_id())
                 WITH CHECK (company_id = current_company_id())',
            tbl
        );
    END $$
    """,
    """
    CREATE FUNCTION deny_mutation() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION '% é append-only (tentativa de %)', TG_TABLE_NAME, TG_OP
            USING ERRCODE = 'restrict_violation';
    END $$
    """,
    # Hierarquias (gestor, departamento pai) não podem ter ciclo. CHECK só pega o ciclo
    # de tamanho 1; este trigger pega A->B->C->A. TG_ARGV[0] = coluna que aponta o pai.
    """
    CREATE FUNCTION prevent_hierarchy_cycle() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        parent_col text := TG_ARGV[0];
        parent_id  uuid := (to_jsonb(NEW) ->> TG_ARGV[0])::uuid;
        has_cycle  boolean;
    BEGIN
        IF parent_id IS NULL THEN
            RETURN NEW;
        END IF;
        -- Serializa mudanças de hierarquia na empresa. Sem a trava, A->B e B->A em
        -- transações simultâneas passam cada uma na própria verificação. Em READ
        -- COMMITTED, a consulta abaixo roda depois da trava e já vê o que a outra
        -- transação gravou.
        PERFORM pg_advisory_xact_lock(
            hashtextextended(TG_TABLE_NAME || ':' || NEW.company_id::text, 0)
        );
        EXECUTE format(
            'WITH RECURSIVE chain(id) AS (
                 SELECT $1
                 UNION
                 SELECT t.%1$I FROM %2$I t JOIN chain c ON t.id = c.id
                  WHERE t.%1$I IS NOT NULL
             )
             SELECT EXISTS (SELECT 1 FROM chain WHERE id = $2)',
            parent_col, TG_TABLE_NAME
        ) INTO has_cycle USING parent_id, NEW.id;
        IF has_cycle THEN
            RAISE EXCEPTION 'ciclo em %.%: % não pode ficar abaixo de %',
                TG_TABLE_NAME, parent_col, parent_id, NEW.id
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
    END $$
    """,
    # Serialização de timestamp para as cadeias de hash. Não depende do TimeZone da
    # sessão: o mesmo instante gera sempre o mesmo texto.
    """
    CREATE FUNCTION utc_iso(ts timestamptz) RETURNS text
    LANGUAGE sql IMMUTABLE AS $$
        SELECT to_char(ts AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
    $$
    """,
]

DOWNGRADE = [
    "DROP FUNCTION utc_iso(timestamptz)",
    "DROP FUNCTION prevent_hierarchy_cycle()",
    "DROP FUNCTION deny_mutation()",
    "DROP FUNCTION enable_tenant_rls(regclass)",
    "DROP FUNCTION current_company_id()",
    f"""
    ALTER DEFAULT PRIVILEGES IN SCHEMA public
        REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM {APP_ROLE}, {SYSTEM_ROLE}
    """,
    f"REVOKE USAGE ON SCHEMA public FROM {APP_ROLE}, {SYSTEM_ROLE}",
    "DROP EXTENSION IF EXISTS earthdistance",
    "DROP EXTENSION IF EXISTS cube",
    "DROP EXTENSION IF EXISTS btree_gist",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
