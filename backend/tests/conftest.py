import os
import random
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config

HOST = os.environ.get("TEST_DB_HOST", "localhost:5433")
DB_NAME = "mundthub_test"
OWNER_DSN = f"postgresql://mundthub_owner:mundthub_owner@{HOST}/{DB_NAME}"
APP_DSN = f"postgresql://mundthub_app:mundthub_app@{HOST}/{DB_NAME}"
SYSTEM_DSN = f"postgresql://mundthub_system:mundthub_system@{HOST}/{DB_NAME}"

BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session", autouse=True)
def migrated_db():
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", OWNER_DSN.replace("postgresql://", "postgresql+asyncpg://"))
    # Ida, volta e ida de novo: os downgrades também são exercitados.
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


@pytest.fixture
def owner():
    with psycopg.connect(OWNER_DSN, autocommit=True) as conn:
        yield conn


@pytest.fixture
def system():
    """mundthub_system: BYPASSRLS, usado para montar o cenário de cada teste."""
    with psycopg.connect(SYSTEM_DSN, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_as():
    """Abre conexões mundthub_app já posicionadas numa empresa (None = sem empresa)."""
    conns = []

    def connect(company_id: uuid.UUID | None) -> psycopg.Connection:
        conn = psycopg.connect(APP_DSN, autocommit=True)
        if company_id is not None:
            conn.execute("SELECT set_config('app.company_id', %s, false)", (str(company_id),))
        conns.append(conn)
        return conn

    yield connect
    for conn in conns:
        conn.close()


@dataclass
class Tenant:
    company_id: uuid.UUID
    department_id: uuid.UUID
    user_id: uuid.UUID
    employee_id: uuid.UUID


def digits(n: int) -> str:
    return "".join(random.choices("0123456789", k=n))


def add_employee(conn: psycopg.Connection, company_id: uuid.UUID, **columns) -> uuid.UUID:
    row = {
        "id": uuid.uuid4(),
        "company_id": company_id,
        "registration_number": digits(8),
        "full_name": "Fulano de Tal",
        "cpf": digits(11),
        "hire_date": date(2025, 1, 6),
        **columns,
    }
    names = ", ".join(row)
    placeholders = ", ".join(f"%({k})s" for k in row)
    conn.execute(f"INSERT INTO employee ({names}) VALUES ({placeholders})", row)
    return row["id"]


@pytest.fixture
def make_tenant(system):
    def make() -> Tenant:
        company_id, department_id, user_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        system.execute(
            "INSERT INTO company (id, legal_name, cnpj) VALUES (%s, 'Empresa Teste LTDA', %s)",
            (company_id, digits(14)),
        )
        system.execute(
            "INSERT INTO department (id, company_id, name, code) VALUES (%s, %s, 'Operação', 'OPS')",
            (department_id, company_id),
        )
        system.execute(
            "INSERT INTO user_account (id, company_id, email) VALUES (%s, %s, %s)",
            (user_id, company_id, f"{user_id}@teste.dev"),
        )
        employee_id = add_employee(
            system, company_id, department_id=department_id, user_account_id=user_id
        )
        return Tenant(company_id, department_id, user_id, employee_id)

    return make
