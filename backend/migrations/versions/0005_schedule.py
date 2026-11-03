"""M3 · Jornada: escalas, dias da escala, vigências por funcionário e feriados.

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-30
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

UPGRADE = [
    # Defaults de tolerância: CLT art. 58 §1º (5 min por marcação, 10 min no dia).
    """
    CREATE TABLE work_schedule (
        id                       uuid PRIMARY KEY,
        company_id               uuid NOT NULL REFERENCES company (id),
        name                     text NOT NULL,
        kind                     text NOT NULL
                                 CHECK (kind IN ('fixed', 'flexible', 'shift', 'hour_bank')),
        entry_tolerance_seconds  integer NOT NULL DEFAULT 300 CHECK (entry_tolerance_seconds >= 0),
        daily_tolerance_seconds  integer NOT NULL DEFAULT 600 CHECK (daily_tolerance_seconds >= 0),
        min_break_seconds        integer NOT NULL DEFAULT 3600 CHECK (min_break_seconds >= 0),
        auto_deduct_break        boolean NOT NULL DEFAULT false,
        night_shift_reduction    boolean NOT NULL DEFAULT true,
        UNIQUE (company_id, id),
        UNIQUE (company_id, name)
    )
    """,
    # end_time < start_time = turno que vira a meia-noite. Horários NULL num dia útil =
    # jornada flexível (só expected_seconds importa).
    """
    CREATE TABLE work_schedule_day (
        id                uuid PRIMARY KEY,
        company_id        uuid NOT NULL,
        work_schedule_id  uuid NOT NULL,
        weekday           smallint NOT NULL CHECK (weekday BETWEEN 0 AND 6),
        start_time        time,
        end_time          time,
        break_start       time,
        break_end         time,
        expected_seconds  integer NOT NULL CHECK (expected_seconds BETWEEN 0 AND 86400),
        is_rest_day       boolean NOT NULL DEFAULT false,
        UNIQUE (work_schedule_id, weekday),
        FOREIGN KEY (company_id, work_schedule_id)
            REFERENCES work_schedule (company_id, id) ON DELETE CASCADE,
        CHECK ((start_time IS NULL) = (end_time IS NULL)),
        CHECK ((break_start IS NULL) = (break_end IS NULL)),
        CHECK (start_time <> end_time),
        CHECK (NOT is_rest_day OR (start_time IS NULL AND break_start IS NULL AND expected_seconds = 0))
    )
    """,
    # Vigência [início, fim). O EXCLUDE impede duas escalas no mesmo dia; buraco entre
    # vigências não é expressável em constraint e aparece na apuração como inconsistência.
    """
    CREATE TABLE employee_schedule (
        id                uuid PRIMARY KEY,
        company_id        uuid NOT NULL,
        employee_id       uuid NOT NULL,
        work_schedule_id  uuid NOT NULL,
        validity          daterange NOT NULL,
        reason            text,
        FOREIGN KEY (company_id, employee_id) REFERENCES employee (company_id, id),
        FOREIGN KEY (company_id, work_schedule_id) REFERENCES work_schedule (company_id, id),
        CHECK (NOT isempty(validity) AND NOT lower_inf(validity)),
        CONSTRAINT employee_schedule_no_overlap
            EXCLUDE USING gist (employee_id WITH =, validity WITH &&)
    )
    """,
    # work_site_id NULL = vale para a empresa toda; preenchido = feriado municipal/estadual
    # só daquela unidade.
    """
    CREATE TABLE holiday (
        id            uuid PRIMARY KEY,
        company_id    uuid NOT NULL REFERENCES company (id),
        work_site_id  uuid,
        observed_on   date NOT NULL,
        name          text NOT NULL,
        kind          text NOT NULL CHECK (kind IN ('national', 'state', 'municipal', 'company')),
        is_half_day   boolean NOT NULL DEFAULT false,
        FOREIGN KEY (company_id, work_site_id) REFERENCES work_site (company_id, id),
        UNIQUE NULLS NOT DISTINCT (company_id, work_site_id, observed_on)
    )
    """,
    "CREATE INDEX holiday_date_idx ON holiday (company_id, observed_on)",
    "SELECT enable_tenant_rls('work_schedule')",
    "SELECT enable_tenant_rls('work_schedule_day')",
    "SELECT enable_tenant_rls('employee_schedule')",
    "SELECT enable_tenant_rls('holiday')",
]

DOWNGRADE = [
    "DROP TABLE holiday",
    "DROP TABLE employee_schedule",
    "DROP TABLE work_schedule_day",
    "DROP TABLE work_schedule",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
