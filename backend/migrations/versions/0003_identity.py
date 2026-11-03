"""M2 · Identidade: contas, papéis, permissões com escopo, sessões e dispositivos.

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-30
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

APP_ROLE = "mundthub_app"

UPGRADE = [
    """
    CREATE TABLE user_account (
        id                   uuid PRIMARY KEY,
        company_id           uuid NOT NULL REFERENCES company (id),
        email                text NOT NULL,
        password_hash        text,
        status               text NOT NULL DEFAULT 'invited'
                             CHECK (status IN ('invited', 'active', 'locked', 'disabled')),
        mfa_secret           text,
        mfa_enabled_at       timestamptz,
        password_changed_at  timestamptz,
        failed_login_count   integer NOT NULL DEFAULT 0 CHECK (failed_login_count >= 0),
        locked_until         timestamptz,
        created_at           timestamptz NOT NULL DEFAULT now(),
        UNIQUE (company_id, id),
        -- Convidado ainda não definiu senha; qualquer outro estado já passou por isso.
        CHECK (status = 'invited' OR password_hash IS NOT NULL),
        CHECK (mfa_enabled_at IS NULL OR mfa_secret IS NOT NULL)
    )
    """,
    "CREATE UNIQUE INDEX user_account_email_uk ON user_account (company_id, lower(email))",
    """
    ALTER TABLE employee
        ADD CONSTRAINT employee_user_account_fk
        FOREIGN KEY (company_id, user_account_id) REFERENCES user_account (company_id, id)
    """,
    # Catálogo global: os códigos fazem parte do software, não são dado do cliente.
    """
    CREATE TABLE permission (
        code         text PRIMARY KEY CHECK (code ~ '^[a-z_]+(:[a-z_]+)+$'),
        module       text NOT NULL,
        description  text NOT NULL
    )
    """,
    f"REVOKE INSERT, UPDATE, DELETE ON permission FROM {APP_ROLE}",
    """
    CREATE TABLE role (
        id          uuid PRIMARY KEY,
        company_id  uuid REFERENCES company (id),
        name        text NOT NULL,
        is_system   boolean NOT NULL DEFAULT false,
        CHECK (is_system = (company_id IS NULL)),
        UNIQUE NULLS NOT DISTINCT (company_id, name)
    )
    """,
    """
    CREATE TABLE role_permission (
        role_id          uuid NOT NULL REFERENCES role (id) ON DELETE CASCADE,
        permission_code  text NOT NULL REFERENCES permission (code),
        scope            text NOT NULL CHECK (
                             scope IN ('self', 'direct_reports', 'org_subtree', 'department', 'company')
                         ),
        PRIMARY KEY (role_id, permission_code)
    )
    """,
    """
    CREATE TABLE user_role (
        company_id           uuid NOT NULL,
        user_account_id      uuid NOT NULL,
        role_id              uuid NOT NULL REFERENCES role (id),
        scope_department_id  uuid,
        granted_at           timestamptz NOT NULL DEFAULT now(),
        granted_by           uuid,
        PRIMARY KEY (user_account_id, role_id),
        FOREIGN KEY (company_id, user_account_id)
            REFERENCES user_account (company_id, id) ON DELETE CASCADE,
        FOREIGN KEY (company_id, scope_department_id) REFERENCES department (company_id, id),
        FOREIGN KEY (company_id, granted_by) REFERENCES user_account (company_id, id)
    )
    """,
    # role_id não dá para cobrir com FK composta: papel de sistema tem company_id NULL.
    # Sob RLS, um papel de outra empresa nem aparece no SELECT (NOT FOUND); pelo
    # mundthub_system, aparece com company_id diferente. Os dois casos são barrados.
    """
    CREATE FUNCTION user_role_check_tenant() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        role_company uuid;
    BEGIN
        SELECT company_id INTO role_company FROM role WHERE id = NEW.role_id;
        IF NOT FOUND OR role_company <> NEW.company_id THEN
            RAISE EXCEPTION 'papel % não pertence à empresa %', NEW.role_id, NEW.company_id
                USING ERRCODE = 'foreign_key_violation';
        END IF;
        RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER user_role_tenant
        BEFORE INSERT OR UPDATE OF role_id, company_id ON user_role
        FOR EACH ROW EXECUTE FUNCTION user_role_check_tenant()
    """,
    """
    CREATE TABLE refresh_token (
        id               uuid PRIMARY KEY,
        company_id       uuid NOT NULL,
        user_account_id  uuid NOT NULL,
        family_id        uuid NOT NULL,
        token_hash       bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
        issued_at        timestamptz NOT NULL DEFAULT now(),
        expires_at       timestamptz NOT NULL,
        revoked_at       timestamptz,
        replaced_by      uuid REFERENCES refresh_token (id),
        ip_address       inet,
        user_agent       text,
        FOREIGN KEY (company_id, user_account_id)
            REFERENCES user_account (company_id, id) ON DELETE CASCADE,
        CHECK (expires_at > issued_at)
    )
    """,
    "CREATE INDEX refresh_token_family_idx ON refresh_token (family_id)",
    # employee_id NULL = aparelho compartilhado (quiosque).
    """
    CREATE TABLE device (
        id                uuid PRIMARY KEY,
        company_id        uuid NOT NULL REFERENCES company (id),
        employee_id       uuid,
        fingerprint_hash  bytea NOT NULL,
        label             text,
        trusted           boolean NOT NULL DEFAULT false,
        first_seen_at     timestamptz NOT NULL DEFAULT now(),
        last_seen_at      timestamptz NOT NULL DEFAULT now(),
        UNIQUE (company_id, id),
        UNIQUE NULLS NOT DISTINCT (company_id, employee_id, fingerprint_hash),
        FOREIGN KEY (company_id, employee_id) REFERENCES employee (company_id, id)
    )
    """,
    # Sem company_id e sem RLS: o e-mail digitado ainda não foi resolvido para uma
    # empresa. Só o mundthub_system (fluxo de login) escreve e lê aqui.
    """
    CREATE TABLE login_attempt (
        id               uuid PRIMARY KEY,
        email_attempted  text NOT NULL,
        ip_address       inet,
        succeeded        boolean NOT NULL,
        failure_reason   text,
        occurred_at      timestamptz NOT NULL DEFAULT now(),
        CHECK (succeeded = (failure_reason IS NULL))
    )
    """,
    f"REVOKE ALL ON login_attempt FROM {APP_ROLE}",
    # Janelas de rate limit: tentativas recentes por e-mail e por IP.
    """
    CREATE INDEX login_attempt_email_idx
        ON login_attempt (lower(email_attempted), occurred_at DESC)
    """,
    "CREATE INDEX login_attempt_ip_idx ON login_attempt (ip_address, occurred_at DESC)",
    "SELECT enable_tenant_rls('user_account')",
    "SELECT enable_tenant_rls('user_role')",
    "SELECT enable_tenant_rls('refresh_token')",
    "SELECT enable_tenant_rls('device')",
    # Papéis de sistema (company_id NULL) são visíveis a todos e editáveis por ninguém
    # pela API.
    "ALTER TABLE role ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE role FORCE ROW LEVEL SECURITY",
    """
    CREATE POLICY tenant_isolation ON role
        USING (company_id IS NULL OR company_id = current_company_id())
        WITH CHECK (company_id = current_company_id())
    """,
    # role_permission herda a visibilidade do papel: a subconsulta em role já passa pelo
    # RLS de role.
    "ALTER TABLE role_permission ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE role_permission FORCE ROW LEVEL SECURITY",
    """
    CREATE POLICY tenant_isolation ON role_permission
        USING (EXISTS (SELECT 1 FROM role r WHERE r.id = role_permission.role_id))
        WITH CHECK (EXISTS (
            SELECT 1 FROM role r
             WHERE r.id = role_permission.role_id
               AND r.company_id = current_company_id()
        ))
    """,
]

DOWNGRADE = [
    "DROP TABLE login_attempt",
    "DROP TABLE device",
    "DROP TABLE refresh_token",
    "DROP TABLE user_role",
    "DROP FUNCTION user_role_check_tenant()",
    "DROP TABLE role_permission",
    "DROP TABLE role",
    "DROP TABLE permission",
    "ALTER TABLE employee DROP CONSTRAINT employee_user_account_fk",
    "DROP TABLE user_account",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
