"""M1 · Organização: empresa, unidades, departamentos, cargos e funcionários.

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-30
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# Padrão de todas as tabelas por empresa: UNIQUE (company_id, id) + FKs compostas
# (company_id, x_id). O RLS isola a leitura, mas a checagem de FK ignora o RLS: sem a FK
# composta, um id de outra empresa passaria (funcionário da empresa A lotado num
# departamento da empresa B). Com ela, a referência cruzada vira erro de FK.
UPGRADE = [
    """
    CREATE TABLE company (
        id          uuid PRIMARY KEY,
        legal_name  text NOT NULL,
        trade_name  text,
        cnpj        text NOT NULL UNIQUE CHECK (cnpj ~ '^[0-9]{14}$'),
        timezone    text NOT NULL DEFAULT 'America/Sao_Paulo',
        status      text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
        created_at  timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE work_site (
        id                 uuid PRIMARY KEY,
        company_id         uuid NOT NULL REFERENCES company (id),
        name               text NOT NULL,
        address            text,
        latitude           numeric(9, 6) CHECK (latitude BETWEEN -90 AND 90),
        longitude          numeric(9, 6) CHECK (longitude BETWEEN -180 AND 180),
        geofence_radius_m  integer NOT NULL DEFAULT 200 CHECK (geofence_radius_m > 0),
        geofence_enforced  boolean NOT NULL DEFAULT false,
        UNIQUE (company_id, id),
        CHECK ((latitude IS NULL) = (longitude IS NULL)),
        CHECK (NOT geofence_enforced OR latitude IS NOT NULL)
    )
    """,
    """
    CREATE TABLE department (
        id                    uuid PRIMARY KEY,
        company_id            uuid NOT NULL REFERENCES company (id),
        parent_department_id  uuid,
        name                  text NOT NULL,
        code                  text NOT NULL,
        UNIQUE (company_id, id),
        UNIQUE (company_id, code),
        FOREIGN KEY (company_id, parent_department_id) REFERENCES department (company_id, id),
        CHECK (parent_department_id <> id)
    )
    """,
    """
    CREATE TABLE position (
        id          uuid PRIMARY KEY,
        company_id  uuid NOT NULL REFERENCES company (id),
        title       text NOT NULL,
        cbo_code    text CHECK (cbo_code ~ '^[0-9]{6}$'),
        UNIQUE (company_id, id),
        UNIQUE (company_id, title)
    )
    """,
    # user_account_id ganha a FK na 0003, quando user_account existir.
    """
    CREATE TABLE employee (
        id                    uuid PRIMARY KEY,
        company_id            uuid NOT NULL REFERENCES company (id),
        user_account_id       uuid UNIQUE,
        department_id         uuid,
        position_id           uuid,
        manager_id            uuid,
        primary_work_site_id  uuid,
        registration_number   text NOT NULL,
        full_name             text NOT NULL,
        cpf                   text NOT NULL CHECK (cpf ~ '^[0-9]{11}$'),
        birth_date            date,
        hire_date             date NOT NULL,
        termination_date      date,
        status                text NOT NULL DEFAULT 'active'
                              CHECK (status IN ('active', 'on_leave', 'terminated')),
        UNIQUE (company_id, id),
        UNIQUE (company_id, registration_number),
        FOREIGN KEY (company_id, department_id) REFERENCES department (company_id, id),
        FOREIGN KEY (company_id, position_id) REFERENCES position (company_id, id),
        FOREIGN KEY (company_id, manager_id) REFERENCES employee (company_id, id),
        FOREIGN KEY (company_id, primary_work_site_id) REFERENCES work_site (company_id, id),
        CONSTRAINT employee_not_own_manager CHECK (id <> manager_id),
        CHECK (termination_date IS NULL OR termination_date >= hire_date),
        -- O inverso não vale: desligamento agendado (aviso prévio) tem data e ainda está ativo.
        CHECK (status <> 'terminated' OR termination_date IS NOT NULL)
    )
    """,
    """
    CREATE TRIGGER employee_no_manager_cycle
        BEFORE INSERT OR UPDATE OF manager_id ON employee
        FOR EACH ROW EXECUTE FUNCTION prevent_hierarchy_cycle('manager_id')
    """,
    """
    CREATE TRIGGER department_no_parent_cycle
        BEFORE INSERT OR UPDATE OF parent_department_id ON department
        FOR EACH ROW EXECUTE FUNCTION prevent_hierarchy_cycle('parent_department_id')
    """,
    "CREATE INDEX employee_manager_idx ON employee (company_id, manager_id)",
    "CREATE INDEX employee_department_idx ON employee (company_id, department_id)",
    # Recontratação: o vínculo anterior é encontrado pelo CPF.
    "CREATE INDEX employee_cpf_idx ON employee (company_id, cpf)",
    "CREATE INDEX department_parent_idx ON department (company_id, parent_department_id)",
    # company é a única tabela em que o tenant é o próprio id.
    "ALTER TABLE company ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE company FORCE ROW LEVEL SECURITY",
    """
    CREATE POLICY tenant_isolation ON company
        USING (id = current_company_id())
        WITH CHECK (id = current_company_id())
    """,
    "SELECT enable_tenant_rls('work_site')",
    "SELECT enable_tenant_rls('department')",
    "SELECT enable_tenant_rls('position')",
    "SELECT enable_tenant_rls('employee')",
]

DOWNGRADE = [
    "DROP TABLE employee",
    "DROP TABLE position",
    "DROP TABLE department",
    "DROP TABLE work_site",
    "DROP TABLE company",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
