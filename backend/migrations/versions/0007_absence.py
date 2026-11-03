"""M5 · Ausências: tipos, solicitações e cadeia de aprovação.

Revision ID: 0007
Revises: 0006
Create Date: 2026-10-30
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE absence_type (
        id                         uuid PRIMARY KEY,
        company_id                 uuid NOT NULL REFERENCES company (id),
        code                       text NOT NULL,
        name                       text NOT NULL,
        is_paid                    boolean NOT NULL,
        requires_attachment        boolean NOT NULL DEFAULT false,
        counts_as_worked           boolean NOT NULL DEFAULT false,
        consumes_vacation_balance  boolean NOT NULL DEFAULT false,
        max_days_per_year          integer CHECK (max_days_per_year > 0),
        UNIQUE (company_id, id),
        UNIQUE (company_id, code)
    )
    """,
    """
    CREATE TABLE absence_request (
        id                      uuid PRIMARY KEY,
        company_id              uuid NOT NULL,
        employee_id             uuid NOT NULL,
        absence_type_id         uuid NOT NULL,
        period                  daterange NOT NULL,
        starts_half_day         boolean NOT NULL DEFAULT false,
        ends_half_day           boolean NOT NULL DEFAULT false,
        reason                  text,
        attachment_document_id  uuid,
        status                  text NOT NULL DEFAULT 'draft'
                                CHECK (status IN ('draft', 'pending', 'approved', 'rejected', 'cancelled')),
        current_step            smallint NOT NULL DEFAULT 0 CHECK (current_step >= 0),
        submitted_at            timestamptz,
        created_at              timestamptz NOT NULL DEFAULT now(),
        UNIQUE (company_id, id),
        FOREIGN KEY (company_id, employee_id) REFERENCES employee (company_id, id),
        FOREIGN KEY (company_id, absence_type_id) REFERENCES absence_type (company_id, id),
        FOREIGN KEY (company_id, attachment_document_id) REFERENCES document (company_id, id),
        CHECK (NOT isempty(period) AND NOT lower_inf(period) AND NOT upper_inf(period)),
        CHECK (status NOT IN ('pending', 'approved', 'rejected') OR submitted_at IS NOT NULL),
        -- Só as aprovadas: pedidos pendentes sobrepostos são legítimos (o funcionário pode
        -- propor alternativas). Barra a corrida de dois gestores aprovando o mesmo período
        -- ao mesmo tempo, que validação na aplicação não pega.
        CONSTRAINT absence_no_overlap
            EXCLUDE USING gist (employee_id WITH =, period WITH &&)
            WHERE (status = 'approved')
    )
    """,
    # approver_user_id pode ficar NULL enquanto o passo está pendente: quem decide é
    # resolvido pelo escopo no momento da decisão (ex.: o gestor pode mudar no meio).
    """
    CREATE TABLE absence_approval (
        id                  uuid PRIMARY KEY,
        company_id          uuid NOT NULL,
        absence_request_id  uuid NOT NULL,
        step                smallint NOT NULL CHECK (step >= 1),
        approver_user_id    uuid,
        decision            text NOT NULL DEFAULT 'pending'
                            CHECK (decision IN ('pending', 'approved', 'rejected')),
        note                text,
        decided_at          timestamptz,
        UNIQUE (absence_request_id, step),
        FOREIGN KEY (company_id, absence_request_id)
            REFERENCES absence_request (company_id, id) ON DELETE CASCADE,
        FOREIGN KEY (company_id, approver_user_id) REFERENCES user_account (company_id, id),
        CHECK ((decision = 'pending') = (decided_at IS NULL)),
        CHECK (decision = 'pending' OR approver_user_id IS NOT NULL)
    )
    """,
    """
    CREATE INDEX absence_request_employee_idx
        ON absence_request USING gist (company_id, employee_id, period)
    """,
    """
    CREATE INDEX absence_request_pending_idx ON absence_request (company_id, status)
        WHERE status = 'pending'
    """,
    """
    CREATE INDEX absence_approval_pending_idx ON absence_approval (company_id, approver_user_id)
        WHERE decision = 'pending'
    """,
    "SELECT enable_tenant_rls('absence_type')",
    "SELECT enable_tenant_rls('absence_request')",
    "SELECT enable_tenant_rls('absence_approval')",
]

DOWNGRADE = [
    "DROP TABLE absence_approval",
    "DROP TABLE absence_request",
    "DROP TABLE absence_type",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
