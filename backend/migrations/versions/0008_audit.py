"""M6 · Auditoria: log append-only com cadeia de hash própria.

Revision ID: 0008
Revises: 0007
Create Date: 2026-10-30
"""
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

# Cadeia separada da do ponto: a auditoria é muito mais volumosa, e dividir a trava
# faria qualquer ação auditada disputar com a batida de ponto.
UPGRADE = [
    """
    CREATE TABLE company_audit_chain (
        company_id  uuid PRIMARY KEY REFERENCES company (id),
        last_seq    bigint NOT NULL DEFAULT 0 CHECK (last_seq >= 0),
        last_hash   bytea NOT NULL DEFAULT decode(repeat('00', 32), 'hex')
    )
    """,
    "INSERT INTO company_audit_chain (company_id) SELECT id FROM company",
    """
    CREATE FUNCTION company_init_audit_chain() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO company_audit_chain (company_id) VALUES (NEW.id);
        RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER company_audit_chain_init
        AFTER INSERT ON company
        FOR EACH ROW EXECUTE FUNCTION company_init_audit_chain()
    """,
    # seq, prev_hash, record_hash e occurred_at são preenchidos pelo trigger.
    # O CHECK de chaves sensíveis é rede de segurança, não o mecanismo: a aplicação
    # mascara antes de gravar, e o CHECK só olha o primeiro nível do jsonb.
    """
    CREATE TABLE audit_log (
        id             uuid PRIMARY KEY,
        company_id     uuid NOT NULL,
        seq            bigint NOT NULL,
        actor_user_id  uuid,
        action         text NOT NULL CHECK (action ~ '^[a-z_]+(\\.[a-z_]+)+$'),
        entity_type    text NOT NULL,
        entity_id      uuid,
        before         jsonb,
        after          jsonb,
        ip_address     inet,
        user_agent     text,
        occurred_at    timestamptz NOT NULL,
        prev_hash      bytea NOT NULL CHECK (octet_length(prev_hash) = 32),
        record_hash    bytea NOT NULL CHECK (octet_length(record_hash) = 32),
        CONSTRAINT audit_log_seq_uk UNIQUE (company_id, seq),
        FOREIGN KEY (company_id, actor_user_id) REFERENCES user_account (company_id, id),
        CHECK (NOT coalesce(before ?| ARRAY['password_hash', 'mfa_secret'], false)),
        CHECK (NOT coalesce(after  ?| ARRAY['password_hash', 'mfa_secret'], false))
    )
    """,
    # Formato v1, congelado (mesma regra de punch_event_canonical). jsonb::text é
    # determinístico: o jsonb normaliza a ordem das chaves.
    """
    CREATE FUNCTION audit_log_canonical(a audit_log) RETURNS text
    LANGUAGE sql STABLE AS $$
        SELECT json_build_array(
            1,
            a.id, a.company_id, a.seq, a.actor_user_id, a.action, a.entity_type, a.entity_id,
            a.before::text, a.after::text, a.ip_address::text, a.user_agent, utc_iso(a.occurred_at)
        )::text
    $$
    """,
    """
    CREATE FUNCTION audit_log_chain() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        chain company_audit_chain%ROWTYPE;
    BEGIN
        SELECT * INTO chain FROM company_audit_chain
         WHERE company_id = NEW.company_id
           FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'empresa % sem cadeia de auditoria', NEW.company_id;
        END IF;

        NEW.seq := chain.last_seq + 1;
        NEW.prev_hash := chain.last_hash;
        NEW.occurred_at := now();
        NEW.record_hash := sha256(NEW.prev_hash || convert_to(audit_log_canonical(NEW), 'UTF8'));

        UPDATE company_audit_chain
           SET last_seq = NEW.seq, last_hash = NEW.record_hash
         WHERE company_id = NEW.company_id;
        RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER audit_log_chain
        BEFORE INSERT ON audit_log
        FOR EACH ROW EXECUTE FUNCTION audit_log_chain()
    """,
    """
    CREATE FUNCTION verify_audit_chain(target_company uuid)
    RETURNS TABLE (seq bigint, problem text)
    LANGUAGE sql STABLE AS $$
        WITH entries AS (
            SELECT a.seq, a.prev_hash, a.record_hash,
                   sha256(a.prev_hash || convert_to(audit_log_canonical(a), 'UTF8')) AS recomputed,
                   lag(a.seq) OVER w AS previous_seq,
                   lag(a.record_hash) OVER w AS previous_hash
              FROM audit_log a
             WHERE a.company_id = target_company
            WINDOW w AS (ORDER BY a.seq)
        )
        SELECT e.seq, x.problem
          FROM entries e
         CROSS JOIN LATERAL (VALUES
             (CASE WHEN e.seq <> coalesce(e.previous_seq, 0) + 1 THEN 'seq_gap' END),
             (CASE WHEN e.prev_hash <> coalesce(e.previous_hash, decode(repeat('00', 32), 'hex'))
                   THEN 'broken_link' END),
             (CASE WHEN e.record_hash <> e.recomputed THEN 'hash_mismatch' END)
         ) AS x(problem)
         WHERE x.problem IS NOT NULL
        UNION ALL
        SELECT c.last_seq, 'chain_head_mismatch'
          FROM company_audit_chain c
          LEFT JOIN audit_log last ON last.company_id = c.company_id AND last.seq = c.last_seq
         WHERE c.company_id = target_company
           AND c.last_seq > 0
           AND last.record_hash IS DISTINCT FROM c.last_hash
        ORDER BY 1
    $$
    """,
    "CREATE TRIGGER audit_log_immutable BEFORE UPDATE OR DELETE ON audit_log "
    "FOR EACH ROW EXECUTE FUNCTION deny_mutation()",
    "CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log "
    "FOR EACH STATEMENT EXECUTE FUNCTION deny_mutation()",
    "CREATE TRIGGER company_audit_chain_no_delete BEFORE DELETE ON company_audit_chain "
    "FOR EACH ROW EXECUTE FUNCTION deny_mutation()",
    # Consultas do auditor por entidade ("o que aconteceu com este ajuste?").
    "CREATE INDEX audit_log_entity_idx ON audit_log (company_id, entity_type, entity_id)",
    "SELECT enable_tenant_rls('company_audit_chain')",
    "SELECT enable_tenant_rls('audit_log')",
]

DOWNGRADE = [
    "DROP FUNCTION verify_audit_chain(uuid)",
    "DROP TABLE audit_log CASCADE",
    "DROP FUNCTION audit_log_chain()",
    "DROP TRIGGER company_audit_chain_init ON company",
    "DROP FUNCTION company_init_audit_chain()",
    "DROP TABLE company_audit_chain",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
