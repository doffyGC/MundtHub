"""M4 · Ponto: batidas imutáveis com NSR e cadeia de hash, ajustes e apuração.

Revision ID: 0006
Revises: 0005
Create Date: 2026-10-30
"""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE company_punch_chain (
        company_id  uuid PRIMARY KEY REFERENCES company (id),
        last_nsr    bigint NOT NULL DEFAULT 0 CHECK (last_nsr >= 0),
        last_hash   bytea NOT NULL DEFAULT decode(repeat('00', 32), 'hex')
    )
    """,
    "INSERT INTO company_punch_chain (company_id) SELECT id FROM company",
    """
    CREATE FUNCTION company_init_punch_chain() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO company_punch_chain (company_id) VALUES (NEW.id);
        RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER company_punch_chain_init
        AFTER INSERT ON company
        FOR EACH ROW EXECUTE FUNCTION company_init_punch_chain()
    """,
    # nsr, prev_hash, record_hash e received_at_server são preenchidos pelo trigger
    # punch_event_chain; o que a aplicação mandar nessas colunas é sobrescrito.
    """
    CREATE TABLE punch_event (
        id                     uuid PRIMARY KEY,
        company_id             uuid NOT NULL,
        employee_id            uuid NOT NULL,
        nsr                    bigint NOT NULL,
        client_uuid            uuid NOT NULL,
        occurred_at_client     timestamptz NOT NULL,
        received_at_server     timestamptz NOT NULL,
        clock_skew_seconds     integer GENERATED ALWAYS AS (
                                   extract(epoch FROM received_at_server - occurred_at_client)::integer
                               ) STORED,
        source                 text NOT NULL
                               CHECK (source IN ('pwa', 'web', 'kiosk', 'import', 'adjustment')),
        declared_direction     text CHECK (declared_direction IN ('in', 'out')),
        latitude               numeric(9, 6) CHECK (latitude BETWEEN -90 AND 90),
        longitude              numeric(9, 6) CHECK (longitude BETWEEN -180 AND 180),
        gps_accuracy_m         integer CHECK (gps_accuracy_m >= 0),
        work_site_id           uuid,
        distance_from_site_m   integer CHECK (distance_from_site_m >= 0),
        geofence_status        text NOT NULL
                               CHECK (geofence_status IN ('inside', 'outside', 'unavailable')),
        device_id              uuid,
        ip_address             inet,
        registered_by_user_id  uuid,
        adjustment_request_id  uuid,
        prev_hash              bytea NOT NULL CHECK (octet_length(prev_hash) = 32),
        record_hash            bytea NOT NULL CHECK (octet_length(record_hash) = 32),
        UNIQUE (company_id, id),
        -- Alvo da FK composta de adjustment_request: o ajuste só aponta para batida do
        -- próprio funcionário.
        UNIQUE (company_id, employee_id, id),
        CONSTRAINT punch_event_client_uuid_uk UNIQUE (company_id, employee_id, client_uuid),
        CONSTRAINT punch_event_nsr_uk UNIQUE (company_id, nsr),
        FOREIGN KEY (company_id, employee_id) REFERENCES employee (company_id, id),
        FOREIGN KEY (company_id, work_site_id) REFERENCES work_site (company_id, id),
        FOREIGN KEY (company_id, device_id) REFERENCES device (company_id, id),
        FOREIGN KEY (company_id, registered_by_user_id) REFERENCES user_account (company_id, id),
        CHECK ((latitude IS NULL) = (longitude IS NULL)),
        CHECK (
            geofence_status = 'unavailable'
            OR (latitude IS NOT NULL AND work_site_id IS NOT NULL AND distance_from_site_m IS NOT NULL)
        ),
        CHECK ((source = 'adjustment') = (adjustment_request_id IS NOT NULL))
    )
    """,
    """
    CREATE TABLE adjustment_request (
        id                      uuid PRIMARY KEY,
        company_id              uuid NOT NULL,
        employee_id             uuid NOT NULL,
        requested_by_user_id    uuid NOT NULL,
        work_date               date NOT NULL,
        kind                    text NOT NULL CHECK (kind IN ('insert', 'disregard', 'replace')),
        target_punch_event_id   uuid,
        proposed_occurred_at    timestamptz,
        reason                  text NOT NULL,
        attachment_document_id  uuid,
        status                  text NOT NULL DEFAULT 'pending'
                                CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled')),
        reviewed_by_user_id     uuid,
        reviewed_at             timestamptz,
        review_note             text,
        created_at              timestamptz NOT NULL DEFAULT now(),
        UNIQUE (company_id, id),
        UNIQUE (company_id, employee_id, id),
        FOREIGN KEY (company_id, employee_id) REFERENCES employee (company_id, id),
        FOREIGN KEY (company_id, requested_by_user_id) REFERENCES user_account (company_id, id),
        FOREIGN KEY (company_id, employee_id, target_punch_event_id)
            REFERENCES punch_event (company_id, employee_id, id),
        FOREIGN KEY (company_id, attachment_document_id) REFERENCES document (company_id, id),
        FOREIGN KEY (company_id, reviewed_by_user_id) REFERENCES user_account (company_id, id),
        CHECK (
            (kind = 'insert'    AND target_punch_event_id IS NULL     AND proposed_occurred_at IS NOT NULL) OR
            (kind = 'disregard' AND target_punch_event_id IS NOT NULL AND proposed_occurred_at IS NULL) OR
            (kind = 'replace'   AND target_punch_event_id IS NOT NULL AND proposed_occurred_at IS NOT NULL)
        ),
        CHECK (
            (status IN ('approved', 'rejected'))
            = (reviewed_by_user_id IS NOT NULL AND reviewed_at IS NOT NULL)
        ),
        -- Segregação de funções: quem pede o ajuste não aprova o próprio pedido.
        CHECK (reviewed_by_user_id <> requested_by_user_id)
    )
    """,
    """
    ALTER TABLE punch_event
        ADD CONSTRAINT punch_event_adjustment_request_fk
        FOREIGN KEY (company_id, employee_id, adjustment_request_id)
        REFERENCES adjustment_request (company_id, employee_id, id)
    """,
    """
    CREATE TABLE punch_disregard (
        punch_event_id         uuid PRIMARY KEY,
        company_id             uuid NOT NULL,
        adjustment_request_id  uuid NOT NULL,
        reason                 text NOT NULL,
        created_at             timestamptz NOT NULL DEFAULT now(),
        created_by_user_id     uuid NOT NULL,
        FOREIGN KEY (company_id, punch_event_id) REFERENCES punch_event (company_id, id),
        FOREIGN KEY (company_id, adjustment_request_id)
            REFERENCES adjustment_request (company_id, id),
        FOREIGN KEY (company_id, created_by_user_id) REFERENCES user_account (company_id, id)
    )
    """,
    # Formato v1 da serialização que entra no hash. Congelado: mudar a lista ou a ordem
    # invalida toda cadeia existente, e uma v2 exigiria guardar a versão por registro.
    # clock_skew_seconds fica de fora porque é derivado (e ainda é NULL no BEFORE trigger).
    """
    CREATE FUNCTION punch_event_canonical(p punch_event) RETURNS text
    LANGUAGE sql STABLE AS $$
        SELECT json_build_array(
            1,
            p.id, p.company_id, p.employee_id, p.nsr, p.client_uuid,
            utc_iso(p.occurred_at_client), utc_iso(p.received_at_server),
            p.source, p.declared_direction,
            p.latitude, p.longitude, p.gps_accuracy_m,
            p.work_site_id, p.distance_from_site_m, p.geofence_status,
            p.device_id, p.ip_address::text, p.registered_by_user_id, p.adjustment_request_id
        )::text
    $$
    """,
    # A trava na linha de company_punch_chain serializa as batidas da empresa (e só dela)
    # até o commit. Sequence não serve para o NSR: não é transacional, e um rollback
    # deixaria buraco. Aqui um rollback desfaz o incremento junto.
    #
    # Reenvio do PWA com o mesmo client_uuid: o trigger devolve NULL e o INSERT não grava
    # nada (0 linhas no RETURNING). NÃO use ON CONFLICT nesta tabela: o conflito é
    # detectado depois deste trigger, e um DO NOTHING silencioso deixaria a cadeia
    # avançada para uma batida que não existe.
    """
    CREATE FUNCTION punch_event_chain() RETURNS trigger
    LANGUAGE plpgsql AS $$
    DECLARE
        chain company_punch_chain%ROWTYPE;
    BEGIN
        SELECT * INTO chain FROM company_punch_chain
         WHERE company_id = NEW.company_id
           FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'empresa % sem cadeia de ponto', NEW.company_id;
        END IF;

        -- Depois da trava: em READ COMMITTED esta consulta já enxerga um reenvio
        -- concorrente que acabou de commitar.
        IF EXISTS (
            SELECT 1 FROM punch_event
             WHERE company_id = NEW.company_id
               AND employee_id = NEW.employee_id
               AND client_uuid = NEW.client_uuid
        ) THEN
            RETURN NULL;
        END IF;

        NEW.nsr := chain.last_nsr + 1;
        NEW.prev_hash := chain.last_hash;
        NEW.received_at_server := now();
        NEW.record_hash := sha256(NEW.prev_hash || convert_to(punch_event_canonical(NEW), 'UTF8'));

        UPDATE company_punch_chain
           SET last_nsr = NEW.nsr, last_hash = NEW.record_hash
         WHERE company_id = NEW.company_id;
        RETURN NEW;
    END $$
    """,
    """
    CREATE TRIGGER punch_event_chain
        BEFORE INSERT ON punch_event
        FOR EACH ROW EXECUTE FUNCTION punch_event_chain()
    """,
    # Uma linha por problema; vazio = cadeia íntegra. Confere sequência, encadeamento,
    # o hash de cada registro e se a cabeça guardada bate com o último registro (pega
    # remoção do final da cadeia).
    """
    CREATE FUNCTION verify_punch_chain(target_company uuid)
    RETURNS TABLE (nsr bigint, problem text)
    LANGUAGE sql STABLE AS $$
        WITH events AS (
            SELECT p.nsr, p.prev_hash, p.record_hash,
                   sha256(p.prev_hash || convert_to(punch_event_canonical(p), 'UTF8')) AS recomputed,
                   lag(p.nsr) OVER w AS previous_nsr,
                   lag(p.record_hash) OVER w AS previous_hash
              FROM punch_event p
             WHERE p.company_id = target_company
            WINDOW w AS (ORDER BY p.nsr)
        )
        SELECT e.nsr, x.problem
          FROM events e
         CROSS JOIN LATERAL (VALUES
             (CASE WHEN e.nsr <> coalesce(e.previous_nsr, 0) + 1 THEN 'nsr_gap' END),
             (CASE WHEN e.prev_hash <> coalesce(e.previous_hash, decode(repeat('00', 32), 'hex'))
                   THEN 'broken_link' END),
             (CASE WHEN e.record_hash <> e.recomputed THEN 'hash_mismatch' END)
         ) AS x(problem)
         WHERE x.problem IS NOT NULL
        UNION ALL
        SELECT c.last_nsr, 'chain_head_mismatch'
          FROM company_punch_chain c
          LEFT JOIN punch_event last ON last.company_id = c.company_id AND last.nsr = c.last_nsr
         WHERE c.company_id = target_company
           AND c.last_nsr > 0
           AND last.record_hash IS DISTINCT FROM c.last_hash
        ORDER BY 1
    $$
    """,
    "CREATE TRIGGER punch_event_immutable BEFORE UPDATE OR DELETE ON punch_event "
    "FOR EACH ROW EXECUTE FUNCTION deny_mutation()",
    "CREATE TRIGGER punch_event_no_truncate BEFORE TRUNCATE ON punch_event "
    "FOR EACH STATEMENT EXECUTE FUNCTION deny_mutation()",
    "CREATE TRIGGER punch_disregard_immutable BEFORE UPDATE OR DELETE ON punch_disregard "
    "FOR EACH ROW EXECUTE FUNCTION deny_mutation()",
    # Na cadeia só o DELETE é proibido: last_nsr/last_hash precisam de UPDATE.
    "CREATE TRIGGER company_punch_chain_no_delete BEFORE DELETE ON company_punch_chain "
    "FOR EACH ROW EXECUTE FUNCTION deny_mutation()",
    # Interpretação recalculável: pode ser apagada e reconstruída a partir das batidas,
    # da escala vigente e das ausências aprovadas.
    """
    CREATE TABLE timesheet_day (
        id                    uuid PRIMARY KEY,
        company_id            uuid NOT NULL,
        employee_id           uuid NOT NULL,
        work_date             date NOT NULL,
        work_schedule_id      uuid,
        schedule_snapshot     jsonb,
        expected_seconds      integer NOT NULL DEFAULT 0 CHECK (expected_seconds >= 0),
        worked_seconds        integer NOT NULL DEFAULT 0 CHECK (worked_seconds >= 0),
        break_seconds         integer NOT NULL DEFAULT 0 CHECK (break_seconds >= 0),
        late_seconds          integer NOT NULL DEFAULT 0 CHECK (late_seconds >= 0),
        early_leave_seconds   integer NOT NULL DEFAULT 0 CHECK (early_leave_seconds >= 0),
        overtime_50_seconds   integer NOT NULL DEFAULT 0 CHECK (overtime_50_seconds >= 0),
        overtime_100_seconds  integer NOT NULL DEFAULT 0 CHECK (overtime_100_seconds >= 0),
        night_real_seconds    integer NOT NULL DEFAULT 0 CHECK (night_real_seconds >= 0),
        night_ficta_seconds   integer NOT NULL DEFAULT 0 CHECK (night_ficta_seconds >= 0),
        absence_seconds       integer NOT NULL DEFAULT 0 CHECK (absence_seconds >= 0),
        balance_seconds       integer NOT NULL DEFAULT 0,
        status                text NOT NULL DEFAULT 'open'
                              CHECK (status IN ('open', 'inconsistent', 'pending_review', 'closed')),
        inconsistencies       text[] NOT NULL DEFAULT '{}',
        computation_version   integer NOT NULL,
        computed_at           timestamptz NOT NULL DEFAULT now(),
        UNIQUE (company_id, id),
        UNIQUE (company_id, employee_id, work_date),
        FOREIGN KEY (company_id, employee_id) REFERENCES employee (company_id, id),
        FOREIGN KEY (company_id, work_schedule_id) REFERENCES work_schedule (company_id, id),
        CHECK ((work_schedule_id IS NULL) = (schedule_snapshot IS NULL))
    )
    """,
    """
    CREATE TABLE timesheet_pair (
        id                  uuid PRIMARY KEY,
        company_id          uuid NOT NULL,
        timesheet_day_id    uuid NOT NULL,
        sequence            smallint NOT NULL CHECK (sequence >= 1),
        punch_in_event_id   uuid NOT NULL,
        punch_out_event_id  uuid,
        seconds             integer NOT NULL DEFAULT 0 CHECK (seconds >= 0),
        kind                text NOT NULL CHECK (kind IN ('work', 'break')),
        UNIQUE (timesheet_day_id, sequence),
        FOREIGN KEY (company_id, timesheet_day_id)
            REFERENCES timesheet_day (company_id, id) ON DELETE CASCADE,
        FOREIGN KEY (company_id, punch_in_event_id) REFERENCES punch_event (company_id, id),
        FOREIGN KEY (company_id, punch_out_event_id) REFERENCES punch_event (company_id, id),
        CHECK (punch_out_event_id <> punch_in_event_id)
    )
    """,
    """
    CREATE TABLE timesheet_period (
        id                       uuid PRIMARY KEY,
        company_id               uuid NOT NULL,
        employee_id              uuid NOT NULL,
        period_start             date NOT NULL,
        period_end               date NOT NULL,
        status                   text NOT NULL DEFAULT 'open'
                                 CHECK (status IN ('open', 'closed', 'acknowledged', 'contested')),
        total_worked_seconds     integer NOT NULL DEFAULT 0 CHECK (total_worked_seconds >= 0),
        total_overtime_seconds   integer NOT NULL DEFAULT 0 CHECK (total_overtime_seconds >= 0),
        closing_balance_seconds  integer NOT NULL DEFAULT 0,
        pdf_document_id          uuid,
        closed_at                timestamptz,
        acknowledged_at          timestamptz,
        acknowledgement_hash     bytea CHECK (octet_length(acknowledgement_hash) = 32),
        FOREIGN KEY (company_id, employee_id) REFERENCES employee (company_id, id),
        FOREIGN KEY (company_id, pdf_document_id) REFERENCES document (company_id, id),
        CHECK (period_end >= period_start),
        CHECK ((status = 'open') = (closed_at IS NULL)),
        CHECK ((status = 'acknowledged') = (acknowledged_at IS NOT NULL AND acknowledgement_hash IS NOT NULL)),
        CONSTRAINT timesheet_period_no_overlap EXCLUDE USING gist (
            employee_id WITH =,
            daterange(period_start, period_end, '[]') WITH &&
        )
    )
    """,
    # §8.6. O índice (company_id, nsr) já vem da constraint punch_event_nsr_uk.
    """
    CREATE INDEX punch_event_employee_time_idx
        ON punch_event (company_id, employee_id, occurred_at_client DESC)
    """,
    """
    CREATE INDEX timesheet_day_employee_date_idx
        ON timesheet_day (company_id, employee_id, work_date DESC)
    """,
    """
    CREATE INDEX timesheet_day_open_idx ON timesheet_day (company_id, work_date)
        WHERE status <> 'closed'
    """,
    """
    CREATE INDEX adjustment_request_pending_idx ON adjustment_request (company_id, status)
        WHERE status = 'pending'
    """,
    "CREATE INDEX timesheet_pair_day_idx ON timesheet_pair (company_id, timesheet_day_id)",
    "SELECT enable_tenant_rls('company_punch_chain')",
    "SELECT enable_tenant_rls('punch_event')",
    "SELECT enable_tenant_rls('adjustment_request')",
    "SELECT enable_tenant_rls('punch_disregard')",
    "SELECT enable_tenant_rls('timesheet_day')",
    "SELECT enable_tenant_rls('timesheet_pair')",
    "SELECT enable_tenant_rls('timesheet_period')",
]

DOWNGRADE = [
    "DROP TABLE timesheet_period",
    "DROP TABLE timesheet_pair",
    "DROP TABLE timesheet_day",
    "DROP FUNCTION verify_punch_chain(uuid)",
    "DROP TABLE punch_disregard",
    # As duas se referenciam; dropar juntas resolve o ciclo de FKs.
    "DROP TABLE adjustment_request, punch_event CASCADE",
    "DROP FUNCTION punch_event_chain()",
    "DROP TRIGGER company_punch_chain_init ON company",
    "DROP FUNCTION company_init_punch_chain()",
    "DROP TABLE company_punch_chain",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
