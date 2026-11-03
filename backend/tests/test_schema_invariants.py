"""Garantias que o schema dá sozinho, independente do código da aplicação."""

import uuid
from datetime import UTC, datetime

import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

from conftest import add_employee


def insert_punch(conn, tenant, client_uuid=None, employee_id=None):
    return conn.execute(
        """
        INSERT INTO punch_event (id, company_id, employee_id, client_uuid,
                                 occurred_at_client, source, geofence_status)
        VALUES (%s, %s, %s, %s, %s, 'pwa', 'unavailable')
        RETURNING nsr
        """,
        (
            uuid.uuid4(),
            tenant.company_id,
            employee_id or tenant.employee_id,
            client_uuid or uuid.uuid4(),
            datetime.now(UTC),
        ),
    ).fetchone()


def chain_problems(conn, company_id, function="verify_punch_chain"):
    return conn.execute(f"SELECT * FROM {function}(%s)", (company_id,)).fetchall()


# --- isolamento entre empresas ------------------------------------------------------


def test_app_role_only_sees_its_own_company(make_tenant, app_as):
    a, b = make_tenant(), make_tenant()
    conn = app_as(a.company_id)

    visible = {row[0] for row in conn.execute("SELECT company_id FROM employee")}

    assert visible == {a.company_id}
    assert b.company_id not in {row[0] for row in conn.execute("SELECT id FROM company")}


def test_app_role_without_company_sees_nothing(make_tenant, app_as):
    make_tenant()
    conn = app_as(None)

    assert conn.execute("SELECT count(*) FROM employee").fetchone() == (0,)


def test_app_role_cannot_write_into_another_company(make_tenant, app_as):
    a, b = make_tenant(), make_tenant()
    conn = app_as(a.company_id)

    with pytest.raises(errors.InsufficientPrivilege):
        add_employee(conn, b.company_id)


def test_reference_across_companies_is_rejected_even_bypassing_rls(make_tenant, system):
    a, b = make_tenant(), make_tenant()

    with pytest.raises(errors.ForeignKeyViolation):
        add_employee(system, a.company_id, department_id=b.department_id)


def test_role_from_another_company_cannot_be_granted(make_tenant, system, app_as):
    a, b = make_tenant(), make_tenant()
    role_of_b = uuid.uuid4()
    system.execute(
        "INSERT INTO role (id, company_id, name) VALUES (%s, %s, 'Supervisor')",
        (role_of_b, b.company_id),
    )
    grant = "INSERT INTO user_role (company_id, user_account_id, role_id) VALUES (%s, %s, %s)"

    with pytest.raises(errors.ForeignKeyViolation):
        app_as(a.company_id).execute(grant, (a.company_id, a.user_id, role_of_b))
    with pytest.raises(errors.ForeignKeyViolation):
        system.execute(grant, (a.company_id, a.user_id, role_of_b))


def test_login_attempt_is_off_limits_to_app_role(app_as):
    with pytest.raises(errors.InsufficientPrivilege):
        app_as(None).execute("SELECT 1 FROM login_attempt")


# --- organização ----------------------------------------------------------------------


def test_manager_hierarchy_cannot_cycle(make_tenant, system):
    t = make_tenant()
    middle = add_employee(system, t.company_id, manager_id=t.employee_id)
    bottom = add_employee(system, t.company_id, manager_id=middle)

    with pytest.raises(errors.IntegrityConstraintViolation, match="ciclo"):
        system.execute("UPDATE employee SET manager_id = %s WHERE id = %s", (bottom, t.employee_id))


# --- ponto ----------------------------------------------------------------------------


def test_punches_get_gapless_nsr_and_a_valid_chain(make_tenant, app_as):
    t = make_tenant()
    conn = app_as(t.company_id)

    nsrs = [insert_punch(conn, t)[0] for _ in range(3)]

    assert nsrs == [1, 2, 3]
    assert chain_problems(conn, t.company_id) == []


def test_nsr_is_per_company(make_tenant, app_as):
    a, b = make_tenant(), make_tenant()
    insert_punch(app_as(a.company_id), a)

    assert insert_punch(app_as(b.company_id), b) == (1,)


def test_resending_the_same_client_uuid_is_a_noop(make_tenant, app_as):
    t = make_tenant()
    conn = app_as(t.company_id)
    client_uuid = uuid.uuid4()

    first = insert_punch(conn, t, client_uuid)
    resend = insert_punch(conn, t, client_uuid)

    assert first == (1,)
    assert resend is None
    assert insert_punch(conn, t) == (2,)
    assert chain_problems(conn, t.company_id) == []


def test_rolled_back_punch_leaves_no_gap(make_tenant, app_as):
    t = make_tenant()
    conn = app_as(t.company_id)
    insert_punch(conn, t)

    with pytest.raises(RuntimeError):
        with conn.transaction():
            insert_punch(conn, t)
            raise RuntimeError("falha depois da batida")

    assert insert_punch(conn, t) == (2,)


@pytest.mark.parametrize(
    "statement",
    ["UPDATE punch_event SET source = 'web'", "DELETE FROM punch_event"],
)
def test_punch_event_is_append_only(make_tenant, app_as, statement):
    t = make_tenant()
    conn = app_as(t.company_id)
    insert_punch(conn, t)

    with pytest.raises(errors.RestrictViolation, match="append-only"):
        conn.execute(statement)


def test_tampering_is_detected_by_chain_verification(make_tenant, app_as, owner):
    t = make_tenant()
    conn = app_as(t.company_id)
    for _ in range(3):
        insert_punch(conn, t)

    # Simula quem tem acesso privilegiado: desliga a proteção e altera a 2ª batida.
    with owner.transaction():
        owner.execute("ALTER TABLE punch_event DISABLE TRIGGER punch_event_immutable")
        owner.execute(
            "UPDATE punch_event SET declared_direction = 'out' WHERE company_id = %s AND nsr = 2",
            (t.company_id,),
        )
        owner.execute("ALTER TABLE punch_event ENABLE TRIGGER punch_event_immutable")

    assert chain_problems(conn, t.company_id) == [(2, "hash_mismatch")]


def test_adjustment_cannot_target_another_employees_punch(make_tenant, system, app_as):
    t = make_tenant()
    other = add_employee(system, t.company_id)
    conn = app_as(t.company_id)
    insert_punch(conn, t)
    punch_id = conn.execute("SELECT id FROM punch_event WHERE company_id = %s", (t.company_id,)).fetchone()[0]

    with pytest.raises(errors.ForeignKeyViolation):
        conn.execute(
            """
            INSERT INTO adjustment_request (id, company_id, employee_id, requested_by_user_id,
                                            work_date, kind, target_punch_event_id, reason)
            VALUES (%s, %s, %s, %s, current_date, 'disregard', %s, 'bati duas vezes')
            """,
            (uuid.uuid4(), t.company_id, other, t.user_id, punch_id),
        )


# --- ausências ------------------------------------------------------------------------


def test_only_approved_absences_are_kept_from_overlapping(make_tenant, app_as):
    t = make_tenant()
    conn = app_as(t.company_id)
    type_id = uuid.uuid4()
    conn.execute(
        "INSERT INTO absence_type (id, company_id, code, name, is_paid) VALUES (%s, %s, 'FER', 'Férias', true)",
        (type_id, t.company_id),
    )

    def request(status, period):
        conn.execute(
            """
            INSERT INTO absence_request (id, company_id, employee_id, absence_type_id,
                                         period, status, submitted_at)
            VALUES (%s, %s, %s, %s, %s::daterange, %s, now())
            """,
            (uuid.uuid4(), t.company_id, t.employee_id, type_id, period, status),
        )

    request("approved", "[2026-12-01,2026-12-16)")
    request("pending", "[2026-12-10,2026-12-20)")

    with pytest.raises(errors.ExclusionViolation):
        request("approved", "[2026-12-15,2026-12-30)")


# --- auditoria ------------------------------------------------------------------------


def test_audit_log_is_chained_and_rejects_secrets(make_tenant, app_as):
    t = make_tenant()
    conn = app_as(t.company_id)
    insert = """
        INSERT INTO audit_log (id, company_id, actor_user_id, action, entity_type, entity_id, after)
        VALUES (%s, %s, %s, 'user.update', 'user_account', %s, %s)
        RETURNING seq
    """

    seqs = [
        conn.execute(insert, (uuid.uuid4(), t.company_id, t.user_id, t.user_id, Jsonb({"status": s}))).fetchone()[0]
        for s in ("active", "locked")
    ]

    assert seqs == [1, 2]
    assert chain_problems(conn, t.company_id, "verify_audit_chain") == []
    with pytest.raises(errors.CheckViolation):
        conn.execute(insert, (uuid.uuid4(), t.company_id, t.user_id, t.user_id, Jsonb({"password_hash": "x"})))
