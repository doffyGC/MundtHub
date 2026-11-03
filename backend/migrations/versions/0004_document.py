"""Documentos (parte de M6), antecipados porque ajustes de ponto e ausências anexam arquivos.

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-30
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE document (
        id                   uuid PRIMARY KEY,
        company_id           uuid NOT NULL REFERENCES company (id),
        owner_employee_id    uuid,
        kind                 text NOT NULL CHECK (
                                 kind IN ('medical_certificate', 'timesheet_pdf', 'contract', 'other')
                             ),
        storage_key          text NOT NULL UNIQUE,
        filename             text NOT NULL,
        mime_type            text NOT NULL,
        size_bytes           bigint NOT NULL CHECK (size_bytes >= 0),
        sha256               bytea NOT NULL CHECK (octet_length(sha256) = 32),
        uploaded_by_user_id  uuid,
        created_at           timestamptz NOT NULL DEFAULT now(),
        retention_until      timestamptz,
        UNIQUE (company_id, id),
        FOREIGN KEY (company_id, owner_employee_id) REFERENCES employee (company_id, id),
        FOREIGN KEY (company_id, uploaded_by_user_id) REFERENCES user_account (company_id, id)
    )
    """,
    "CREATE INDEX document_owner_idx ON document (company_id, owner_employee_id)",
    # Alimenta o job de expurgo LGPD.
    """
    CREATE INDEX document_retention_idx ON document (retention_until)
        WHERE retention_until IS NOT NULL
    """,
    "SELECT enable_tenant_rls('document')",
]

DOWNGRADE = [
    "DROP TABLE document",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
