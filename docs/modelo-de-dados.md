# Modelo de dados — MundtHub

> Escopo: **Onda 1** (organização, identidade, jornada, ponto, ajustes, espelho) mais os
> módulos de **ausências** e **auditoria**, que já entram no schema porque adicioná-los
> depois exigiria migração destrutiva.
> Stack alvo: PostgreSQL 16, SQLAlchemy 2.0 async, Alembic.

---

## 1. Convenções

| Assunto | Decisão | Motivo |
|---|---|---|
| Nomes | `snake_case`, tabelas no **singular** (`punch_event`) | Consistência com o mapeamento ORM 1 classe = 1 tabela |
| Chave primária | `uuid` v7 gerada na aplicação | Ordenável por tempo (índice feliz), não vaza cardinalidade, não colide entre tenants |
| Datas/horas | `timestamptz` sempre em UTC; timezone fica em `company.timezone` | Conversão só na borda (API/UI) |
| Durações | `integer` em **segundos** | Nunca float. Segundos (e não minutos) por causa da hora ficta noturna de 52min30s |
| Dinheiro | `numeric(14,2)` | Nunca float |
| Enums | `text` + `CHECK (x IN (...))` | Migração trivial; `ALTER TYPE` do Postgres não permite remover valor |
| Exclusão | **Não existe soft delete genérico.** Entidades com ciclo de vida usam `status` ou data de fim (`termination_date`, `valid_to`) | `deleted_at` espalhado vaza para toda query e é esquecido em uma delas |
| Multi-tenant | `company_id` em **toda** tabela de domínio + RLS | Ver §8.1 |
| Auditoria | Toda escrita sensível grava em `audit_log` | Ver §7 |
| FKs entre entidades da empresa | Compostas: `(company_id, x_id) → x(company_id, id)` | A checagem de FK ignora o RLS; sem isso um id de outra empresa passaria |

Extensões necessárias: `btree_gist` (constraints de exclusão com `uuid`), `cube` +
`earthdistance` (geofencing). `sha256()` é nativo desde o PG 11, então `pgcrypto` não é preciso.

Papéis de banco: `mundthub_owner` (migrations), `mundthub_app` (API, sujeito a RLS) e
`mundthub_system` (`BYPASSRLS`, só para login e jobs entre empresas).

---

## 2. Mapa dos módulos

```mermaid
flowchart LR
    M1["M1 · Organização<br/>empresa, unidades,<br/>departamentos, pessoas"]
    M2["M2 · Identidade<br/>contas, papéis,<br/>permissões, sessões"]
    M3["M3 · Jornada<br/>escalas, feriados,<br/>vigências"]
    M4["M4 · Ponto<br/>batidas, ajustes,<br/>apuração, espelho"]
    M5["M5 · Ausências<br/>tipos, solicitações,<br/>aprovações"]
    M6["M6 · Auditoria<br/>log encadeado,<br/>documentos"]

    M1 --> M2
    M1 --> M3
    M3 --> M4
    M1 --> M4
    M5 --> M4
    M4 --> M6
    M5 --> M6
    M2 --> M6
```

`M5 → M4` porque uma ausência aprovada altera a apuração do dia (falta abonada não vira
desconto). `M3 → M4` porque a jornada vigente define o esperado do dia.

---

## 3. M1 — Organização

```mermaid
erDiagram
    COMPANY ||--o{ WORK_SITE : "tem"
    COMPANY ||--o{ DEPARTMENT : "tem"
    COMPANY ||--o{ POSITION : "tem"
    COMPANY ||--o{ EMPLOYEE : "emprega"
    DEPARTMENT ||--o{ DEPARTMENT : "subordina"
    DEPARTMENT ||--o{ EMPLOYEE : "lota"
    POSITION ||--o{ EMPLOYEE : "classifica"
    EMPLOYEE ||--o{ EMPLOYEE : "gerencia"
    WORK_SITE ||--o{ EMPLOYEE : "sede de"

    COMPANY {
        uuid id PK
        text legal_name
        text trade_name
        text cnpj UK
        text timezone "IANA, ex America/Sao_Paulo"
        text status "active|suspended"
        timestamptz created_at
    }

    WORK_SITE {
        uuid id PK
        uuid company_id FK
        text name
        text address
        numeric latitude
        numeric longitude
        int geofence_radius_m "raio de tolerancia"
        bool geofence_enforced "false = so registra, nao bloqueia"
    }

    DEPARTMENT {
        uuid id PK
        uuid company_id FK
        uuid parent_department_id FK
        text name
        text code UK
    }

    POSITION {
        uuid id PK
        uuid company_id FK
        text title
        text cbo_code "opcional"
    }

    EMPLOYEE {
        uuid id PK
        uuid company_id FK
        uuid user_account_id FK "nullable, 1-1"
        uuid department_id FK
        uuid position_id FK
        uuid manager_id FK "auto-referencia"
        uuid primary_work_site_id FK
        text registration_number UK "matricula"
        text full_name
        text cpf
        date birth_date
        date hire_date
        date termination_date "nullable"
        text status "active|on_leave|terminated"
    }
```

**Decisões**

- **`employee` é o vínculo, não a pessoa.** Recontratação gera uma nova linha, ligada à
  anterior pelo CPF. O caminho de evolução, se precisar, é extrair uma tabela `person` e
  apontar `employee.person_id` — migração aditiva, sem perda.
- **Hierarquia por `manager_id`**, consultada com CTE recursiva. Não use `ltree` agora:
  a profundidade real de uma PME é 3–4 níveis e a CTE resolve em microssegundos.
  Precisa de um `CHECK` anti-ciclo (§8.5).
- `department` também é hierárquico, mas é **estrutura administrativa**, separada da
  cadeia de comando. As duas divergem na prática (alguém lotado em TI reportando ao
  diretor financeiro) e misturá-las quebra o escopo do RBAC.
- **`geofence_enforced` default `false`.** GPS de celular erra 50m+ com facilidade;
  bloquear batida por GPS impede funcionário legítimo de registrar jornada. O padrão é
  registrar o desvio e mandar para revisão do gestor.

---

## 4. M2 — Identidade e autorização

```mermaid
erDiagram
    COMPANY ||--o{ USER_ACCOUNT : "tem"
    USER_ACCOUNT ||--o| EMPLOYEE : "e"
    USER_ACCOUNT ||--o{ USER_ROLE : "recebe"
    ROLE ||--o{ USER_ROLE : "atribuido em"
    ROLE ||--o{ ROLE_PERMISSION : "concede"
    PERMISSION ||--o{ ROLE_PERMISSION : "concedida por"
    USER_ACCOUNT ||--o{ REFRESH_TOKEN : "possui"
    USER_ACCOUNT ||--o{ LOGIN_ATTEMPT : "gera"
    EMPLOYEE ||--o{ DEVICE : "registra"

    USER_ACCOUNT {
        uuid id PK
        uuid company_id FK
        text email UK "unico por empresa"
        text password_hash "argon2id"
        text status "invited|active|locked|disabled"
        text mfa_secret "nullable, TOTP cifrado"
        timestamptz mfa_enabled_at
        timestamptz password_changed_at
        int failed_login_count
        timestamptz locked_until
    }

    PERMISSION {
        text code PK "ex absence:approve"
        text module
        text description
    }

    ROLE {
        uuid id PK
        uuid company_id FK "NULL = papel de sistema"
        text name
        bool is_system
    }

    ROLE_PERMISSION {
        uuid role_id PK_FK
        text permission_code PK_FK
        text scope "self|direct_reports|org_subtree|department|company"
    }

    USER_ROLE {
        uuid user_account_id PK_FK
        uuid role_id PK_FK
        uuid scope_department_id FK "nullable, estreita o escopo"
        timestamptz granted_at
        uuid granted_by FK
    }

    REFRESH_TOKEN {
        uuid id PK
        uuid user_account_id FK
        uuid family_id "raiz da rotacao"
        bytea token_hash "sha256 do token"
        timestamptz expires_at
        timestamptz revoked_at
        uuid replaced_by FK
        inet ip_address
        text user_agent
    }

    DEVICE {
        uuid id PK
        uuid company_id FK
        uuid employee_id FK
        bytea fingerprint_hash
        text label
        bool trusted
        timestamptz first_seen_at
        timestamptz last_seen_at
    }

    LOGIN_ATTEMPT {
        uuid id PK
        text email_attempted
        inet ip_address
        bool succeeded
        text failure_reason
        timestamptz occurred_at
    }
```

**Decisões**

- **`user_account` separado de `employee`.** Existem os dois casos assimétricos na vida
  real: funcionário de chão de fábrica que bate ponto em quiosque e nunca faz login
  (employee sem user), e contador terceirizado que só lê relatórios (user sem employee).
  Fundir as duas tabelas quebra os dois.
- **O escopo mora em `role_permission`, não em `role`.** É o que permite `absence:approve`
  significar "meu time" para o Gestor e "a empresa inteira" para o RH — mesma permissão,
  escopos diferentes. `user_role.scope_department_id` estreita ainda mais na atribuição
  (um analista de RH responsável só pela Operação).
- **`permission` é catálogo global**, sem `company_id`. Os códigos são parte do software,
  não dado do cliente.
- **`refresh_token` com `family_id` + `replaced_by`** implementa rotação com detecção de
  reuso: se um token já substituído for apresentado, revogue a família inteira — é sinal
  de token roubado.
- `login_attempt` **não tem `company_id`**: o e-mail digitado no login ainda não foi
  resolvido para uma empresa, e responder de forma diferente para e-mail inexistente
  vira enumeração de usuários.

### Resolução de escopo

Toda listagem de pessoas passa por um resolvedor central que traduz `(user, permission)`
no conjunto de `employee_id` visíveis:

| Escopo | Conjunto retornado |
|---|---|
| `self` | O próprio `employee` do usuário |
| `direct_reports` | `self` + subordinados diretos (`manager_id = self`) |
| `org_subtree` | `self` + toda a subárvore de comando (CTE recursiva) |
| `department` | Todos do departamento (e subdepartamentos), limitado por `scope_department_id` se presente |
| `company` | Todos da empresa |

Isso é o que substitui o `if role == 'admin'` espalhado pelo código.

---

## 5. M3 — Jornada e calendário

```mermaid
erDiagram
    COMPANY ||--o{ WORK_SCHEDULE : "define"
    WORK_SCHEDULE ||--o{ WORK_SCHEDULE_DAY : "detalha"
    WORK_SCHEDULE ||--o{ EMPLOYEE_SCHEDULE : "vigora em"
    EMPLOYEE ||--o{ EMPLOYEE_SCHEDULE : "cumpre"
    COMPANY ||--o{ HOLIDAY : "observa"
    WORK_SITE ||--o{ HOLIDAY : "restringe"

    WORK_SCHEDULE {
        uuid id PK
        uuid company_id FK
        text name
        text kind "fixed|flexible|shift|hour_bank"
        int entry_tolerance_seconds "tolerancia CLT art 58"
        int daily_tolerance_seconds
        int min_break_seconds
        bool auto_deduct_break "desconta intervalo nao registrado"
        bool night_shift_reduction "aplica hora ficta 52min30s"
    }

    WORK_SCHEDULE_DAY {
        uuid id PK
        uuid work_schedule_id FK
        int weekday "0=domingo"
        time start_time
        time end_time "menor que start = vira meia-noite"
        time break_start
        time break_end
        int expected_seconds
        bool is_rest_day
    }

    EMPLOYEE_SCHEDULE {
        uuid id PK
        uuid company_id FK
        uuid employee_id FK
        uuid work_schedule_id FK
        daterange validity "vigencia, sem sobreposicao"
        text reason
    }

    HOLIDAY {
        uuid id PK
        uuid company_id FK
        uuid work_site_id FK "nullable = toda a empresa"
        date observed_on
        text name
        text kind "national|state|municipal|company"
        bool is_half_day
    }
```

**Decisões**

- **A jornada é temporal, não um FK no `employee`.** Essa é a decisão mais importante do
  módulo. Se alguém muda de escala em março, reprocessar fevereiro precisa da escala
  antiga. `EMPLOYEE_SCHEDULE.validity` como `daterange` com constraint de exclusão (§8.4)
  garante no máximo uma jornada vigente por dia. Buraco entre vigências não é expressável
  em constraint; a apuração marca o dia como `inconsistent`.
- **`end_time < start_time` significa turno que cruza a meia-noite.** Não invente uma
  coluna `crosses_midnight`: ela pode contradizer os horários e vira fonte de bug.
- `holiday.work_site_id` existe porque feriado municipal só vale para a unidade daquela
  cidade — empresa com filiais em estados diferentes precisa disso.

---

## 6. M4 — Ponto (o núcleo)

```mermaid
erDiagram
    COMPANY ||--|| COMPANY_PUNCH_CHAIN : "ancora"
    EMPLOYEE ||--o{ PUNCH_EVENT : "registra"
    WORK_SITE ||--o{ PUNCH_EVENT : "localiza"
    PUNCH_EVENT ||--o| PUNCH_DISREGARD : "desconsiderada por"
    ADJUSTMENT_REQUEST ||--o{ PUNCH_DISREGARD : "produz"
    ADJUSTMENT_REQUEST ||--o| PUNCH_EVENT : "produz"
    EMPLOYEE ||--o{ ADJUSTMENT_REQUEST : "solicita"
    EMPLOYEE ||--o{ TIMESHEET_DAY : "apura"
    TIMESHEET_DAY ||--o{ TIMESHEET_PAIR : "compoe"
    PUNCH_EVENT ||--o{ TIMESHEET_PAIR : "abre-fecha"
    EMPLOYEE ||--o{ TIMESHEET_PERIOD : "fecha"

    COMPANY_PUNCH_CHAIN {
        uuid company_id PK
        bigint last_nsr
        bytea last_hash
    }

    PUNCH_EVENT {
        uuid id PK
        uuid company_id FK
        uuid employee_id FK
        bigint nsr UK "sequencial por empresa, sem buraco"
        uuid client_uuid "idempotencia do PWA offline"
        timestamptz occurred_at_client "relogio do aparelho"
        timestamptz received_at_server "confiavel"
        int clock_skew_seconds "gerado"
        text source "pwa|web|kiosk|import|adjustment"
        text declared_direction "in|out|NULL, informativo"
        numeric latitude
        numeric longitude
        int gps_accuracy_m
        uuid work_site_id FK "nullable"
        int distance_from_site_m
        text geofence_status "inside|outside|unavailable"
        uuid device_id FK
        inet ip_address
        uuid registered_by_user_id FK "quiosque/manual"
        uuid adjustment_request_id FK "nullable"
        bytea prev_hash
        bytea record_hash
    }

    PUNCH_DISREGARD {
        uuid punch_event_id PK_FK
        uuid adjustment_request_id FK
        text reason
        timestamptz created_at
        uuid created_by_user_id FK
    }

    ADJUSTMENT_REQUEST {
        uuid id PK
        uuid company_id FK
        uuid employee_id FK
        uuid requested_by_user_id FK
        date work_date
        text kind "insert|disregard|replace"
        uuid target_punch_event_id FK "nullable"
        timestamptz proposed_occurred_at "nullable"
        text reason
        uuid attachment_document_id FK
        text status "pending|approved|rejected|cancelled"
        uuid reviewed_by_user_id FK
        timestamptz reviewed_at
        text review_note
    }

    TIMESHEET_DAY {
        uuid id PK
        uuid company_id FK
        uuid employee_id FK
        date work_date UK
        uuid work_schedule_id FK "vigente no dia"
        jsonb schedule_snapshot
        int expected_seconds
        int worked_seconds
        int break_seconds
        int late_seconds
        int early_leave_seconds
        int overtime_50_seconds
        int overtime_100_seconds
        int night_real_seconds
        int night_ficta_seconds
        int absence_seconds
        int balance_seconds "banco de horas do dia"
        text status "open|inconsistent|pending_review|closed"
        text[] inconsistencies
        int computation_version
        timestamptz computed_at
    }

    TIMESHEET_PAIR {
        uuid id PK
        uuid timesheet_day_id FK
        int sequence
        uuid punch_in_event_id FK
        uuid punch_out_event_id FK "nullable = par aberto"
        int seconds
        text kind "work|break"
    }

    TIMESHEET_PERIOD {
        uuid id PK
        uuid company_id FK
        uuid employee_id FK
        date period_start
        date period_end
        text status "open|closed|acknowledged|contested"
        int total_worked_seconds
        int total_overtime_seconds
        int closing_balance_seconds
        uuid pdf_document_id FK
        timestamptz closed_at
        timestamptz acknowledged_at
        bytea acknowledgement_hash
    }
```

### 6.1 A separação que sustenta o módulo

`PUNCH_EVENT` é **fato bruto e imutável**. `TIMESHEET_DAY` é **interpretação, sempre
recalculável**. Nada em `timesheet_day` é fonte de verdade: apague a tabela inteira e ela
se reconstrói a partir dos eventos, da escala vigente e das ausências aprovadas.

Isso resolve três problemas de uma vez:

1. Regra de cálculo errada descoberta em junho? Bump em `computation_version`, reprocessa,
   histórico legal intacto.
2. Ajuste aprovado? Recalcula só aquele dia daquela pessoa.
3. Auditoria pergunta "por que deu 8h12?" — `timesheet_pair` mostra exatamente quais
   batidas formaram o total, e `schedule_snapshot` mostra qual regra foi aplicada.

### 6.2 Imutabilidade na prática

Nenhum `UPDATE` ou `DELETE` toca `punch_event` (§8.2 aplica o trigger). As três operações
que o usuário enxerga como "editar ponto" viram:

| Ação na UI | O que acontece no banco |
|---|---|
| Esqueci de bater a saída | `adjustment_request(kind='insert')` → aprovada → novo `punch_event` com `source='adjustment'` |
| Bati duas vezes por engano | `adjustment_request(kind='disregard')` → aprovada → linha em `punch_disregard` |
| Bati 8h05, era 8h00 | `adjustment_request(kind='replace')` → aprovada → `punch_disregard` do original **e** novo `punch_event` |

O evento original nunca some. A apuração ignora eventos que têm linha em `punch_disregard`.

### 6.3 NSR e cadeia de hash

O NSR precisa ser **sequencial e sem buracos** por empresa — e `SEQUENCE` do Postgres não
serve, porque sequências não são transacionais (rollback deixa buraco). A cadeia de hash
tem o mesmo requisito: para calcular `prev_hash` você precisa saber qual foi o último
registro, o que obriga serialização.

Ambos são resolvidos pela mesma trava:

```sql
-- dentro da transação de inserção da batida
SELECT last_nsr, last_hash
  FROM company_punch_chain
 WHERE company_id = :company_id
   FOR UPDATE;                       -- serializa por empresa, não globalmente
```

`record_hash = sha256(prev_hash || canonical(evento))`, onde `canonical()` é uma
serialização de **ordem de campos fixa e documentada** — mudar essa ordem invalida a
cadeia inteira, então ela é congelada (formato v1).

**Implementado no banco, não na aplicação:** o trigger `punch_event_chain` faz o
`FOR UPDATE` acima, atribui `nsr`/`prev_hash`/`record_hash`/`received_at_server` e avança a
cadeia. A aplicação só faz `INSERT`; nenhum caminho de código consegue gravar batida fora
da cadeia. `verify_punch_chain(company_id)` (e `verify_audit_chain`) lista os problemas.
Reenvio com o mesmo `client_uuid` vira `INSERT` de 0 linhas — **não usar `ON CONFLICT`**
em `punch_event`: o conflito é detectado depois do trigger e deixaria a cadeia avançada.

**Sobre o alcance real da proteção:** um SHA-256 encadeado detecta adulteração de um
registro isolado, mas quem tem escrita no banco pode recalcular a cadeia inteira. O que
efetivamente protege é **ancorar a cabeça da cadeia fora do banco**: um job diário grava o
`last_hash` do dia em outro lugar (e-mail para o RH, bucket separado, log externo). Sem
essa âncora, a cadeia é integridade contra corrupção e erro, não contra atacante com acesso
privilegiado — vale ser honesto sobre isso no README.

### 6.4 Batida offline (PWA)

O PWA gera `client_uuid` localmente, enfileira em IndexedDB e sincroniza quando houver rede.
Três consequências no schema:

- `UNIQUE (company_id, employee_id, client_uuid)` torna a sincronização idempotente —
  reenvio vira `ON CONFLICT DO NOTHING`, não batida duplicada. O par inclui `employee_id`
  para que um cliente malicioso não consiga sequestrar o registro de outra pessoa
  adivinhando UUID.
- `occurred_at_client` e `received_at_server` são colunas **separadas**. O relógio do
  celular é manipulável; `clock_skew_seconds` grande é sinal de fraude e joga o dia para
  `status='pending_review'` — nunca rejeição silenciosa, que faria o funcionário perder
  o registro de jornada.
- O **NSR é atribuído no servidor**, na sincronização. Nunca no cliente: ele não tem como
  saber a sequência da empresa.

Consequência importante e contraintuitiva: **a ordem de NSR não é a ordem cronológica**.
Quem sincroniza depois recebe NSR maior mesmo tendo batido antes. A apuração ordena por
`occurred_at_client`; a cadeia de hash ordena por NSR. São eixos diferentes de propósito.

### 6.5 Turno noturno

- `work_date` é o dia de **início do turno**, não a data do calendário da batida. Quem entra
  23h de segunda e sai 7h de terça tem um único `timesheet_day` com `work_date` = segunda,
  e um `timesheet_pair` cujas duas batidas caem em datas diferentes.
- Hora noturna reduzida (22h–05h, 52min30s): `night_real_seconds` guarda o tempo de relógio,
  `night_ficta_seconds` o tempo legal. A conversão (`× 8/7`) é aplicada **sobre o total do
  dia**, uma vez, com arredondamento half-up — nunca por par, senão o erro de arredondamento
  acumula.

---

## 7. M5 e M6 — Ausências, auditoria e documentos

```mermaid
erDiagram
    COMPANY ||--o{ ABSENCE_TYPE : "define"
    ABSENCE_TYPE ||--o{ ABSENCE_REQUEST : "classifica"
    EMPLOYEE ||--o{ ABSENCE_REQUEST : "solicita"
    ABSENCE_REQUEST ||--o{ ABSENCE_APPROVAL : "percorre"
    DOCUMENT ||--o{ ABSENCE_REQUEST : "comprova"
    COMPANY ||--|| COMPANY_AUDIT_CHAIN : "ancora"
    COMPANY ||--o{ AUDIT_LOG : "acumula"
    COMPANY ||--o{ DOCUMENT : "armazena"

    ABSENCE_TYPE {
        uuid id PK
        uuid company_id FK
        text code
        text name
        bool is_paid
        bool requires_attachment
        bool counts_as_worked "atestado conta como jornada"
        bool consumes_vacation_balance
        int max_days_per_year
    }

    ABSENCE_REQUEST {
        uuid id PK
        uuid company_id FK
        uuid employee_id FK
        uuid absence_type_id FK
        daterange period "sem sobreposicao entre aprovadas"
        bool starts_half_day
        bool ends_half_day
        text reason
        uuid attachment_document_id FK
        text status "draft|pending|approved|rejected|cancelled"
        int current_step
        timestamptz submitted_at
    }

    ABSENCE_APPROVAL {
        uuid id PK
        uuid absence_request_id FK
        int step "1=gestor, 2=RH"
        uuid approver_user_id FK
        text decision "pending|approved|rejected"
        text note
        timestamptz decided_at
    }

    COMPANY_AUDIT_CHAIN {
        uuid company_id PK
        bigint last_seq
        bytea last_hash
    }

    AUDIT_LOG {
        uuid id PK
        uuid company_id FK
        bigint seq UK
        uuid actor_user_id FK "NULL = sistema"
        text action "ex punch.adjust.approve"
        text entity_type
        uuid entity_id
        jsonb before
        jsonb after
        inet ip_address
        text user_agent
        timestamptz occurred_at
        bytea prev_hash
        bytea record_hash
    }

    DOCUMENT {
        uuid id PK
        uuid company_id FK
        uuid owner_employee_id FK "nullable"
        text kind "medical_certificate|timesheet_pdf|contract"
        text storage_key
        text filename
        text mime_type
        bigint size_bytes
        bytea sha256
        uuid uploaded_by_user_id FK
        timestamptz created_at
        timestamptz retention_until "LGPD"
    }
```

**Decisões**

- **Duas cadeias de hash separadas**, `company_punch_chain` e `company_audit_chain`. A do
  ponto é o registro legal e tem requisito de sequência sem buraco; a de auditoria cobre
  toda ação sensível e é muito mais volumosa. Unificá-las faria toda leitura de perfil
  disputar a mesma trava da batida de ponto.
- **`absence_approval` é tabela, não colunas em `absence_request`.** A cadeia
  funcionário → gestor → RH tem número variável de passos por tipo de ausência, e você
  quer o histórico de quem decidiu o quê, inclusive das rejeições intermediárias.
- **`counts_as_worked` no tipo, não na solicitação.** É política da empresa, definida uma
  vez, não decidida caso a caso por quem aprova.
- **`document.retention_until`** existe porque atestado médico é dado pessoal sensível sob
  a LGPD. Sem uma coluna de retenção, o job de expurgo nunca é escrito.
- **`audit_log.before`/`after` em `jsonb`** com **campos sensíveis mascarados na escrita**
  (nunca grave `password_hash` ou `mfa_secret` no diff — o log de auditoria costuma ter
  leitura mais ampla que a tabela original).

---

## 8. Invariantes aplicadas no banco

Regra geral: se a integridade importa, ela mora no schema. Validação na aplicação é
mensagem de erro amigável, não garantia.

### 8.1 Isolamento entre empresas (RLS)

```sql
ALTER TABLE punch_event ENABLE ROW LEVEL SECURITY;
ALTER TABLE punch_event FORCE  ROW LEVEL SECURITY;   -- vale até para o dono da tabela

CREATE POLICY tenant_isolation ON punch_event
    USING (company_id = current_setting('app.company_id', true)::uuid);
```

A aplicação abre cada transação com `SET LOCAL app.company_id = :id` e **conecta com um
role que não é o dono das tabelas nem superusuário** — sem isso, o RLS é silenciosamente
ignorado e você tem uma falsa sensação de isolamento. As migrations rodam com outro role.

### 8.2 Append-only

```sql
CREATE FUNCTION deny_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% é append-only (tentativa de %)', TG_TABLE_NAME, TG_OP;
END $$;

CREATE TRIGGER punch_event_immutable
    BEFORE UPDATE OR DELETE ON punch_event
    FOR EACH ROW EXECUTE FUNCTION deny_mutation();
```

Mesmo trigger em `audit_log`, `punch_disregard` e `company_punch_chain` (nesta última, só
`DELETE` — o `last_nsr` precisa de update).

### 8.3 Idempotência e sequência do ponto

```sql
ALTER TABLE punch_event
    ADD CONSTRAINT punch_event_client_uuid_uk
        UNIQUE (company_id, employee_id, client_uuid),
    ADD CONSTRAINT punch_event_nsr_uk
        UNIQUE (company_id, nsr);
```

### 8.4 Vigências e períodos sem sobreposição

```sql
CREATE EXTENSION IF NOT EXISTS btree_gist;

ALTER TABLE employee_schedule
    ADD CONSTRAINT employee_schedule_no_overlap
    EXCLUDE USING gist (employee_id WITH =, validity WITH &&);

ALTER TABLE absence_request
    ADD CONSTRAINT absence_no_overlap
    EXCLUDE USING gist (employee_id WITH =, period WITH &&)
    WHERE (status = 'approved');
```

A segunda é a que impede o clássico "férias aprovadas duas vezes no mesmo período por dois
gestores diferentes em requests simultâneos" — condição de corrida que validação na
aplicação não pega.

### 8.5 Coerência da hierarquia

```sql
ALTER TABLE employee
    ADD CONSTRAINT employee_not_own_manager CHECK (id <> manager_id);
```

Ciclos mais longos (A→B→C→A) não são expressáveis em `CHECK`; ficam num trigger que roda a
CTE recursiva na atribuição de gestor.

### 8.6 Índices que importam desde o dia 1

```sql
CREATE INDEX ON punch_event (company_id, employee_id, occurred_at_client DESC);
CREATE INDEX ON punch_event (company_id, nsr);
CREATE INDEX ON timesheet_day (company_id, employee_id, work_date DESC);
CREATE INDEX ON timesheet_day (company_id, work_date) WHERE status <> 'closed';
CREATE INDEX ON adjustment_request (company_id, status) WHERE status = 'pending';
CREATE INDEX ON audit_log (company_id, seq DESC);
CREATE INDEX ON employee (company_id, manager_id);
```

Os índices parciais em `status` são os que sustentam a caixa de entrada do gestor, que é a
tela mais acessada do sistema depois da própria batida.

---

## 9. Fora de escopo agora (e por quê)

| Item | Quando | Motivo de adiar |
|---|---|---|
| Particionamento de `punch_event` por mês | Quando passar de ~5M linhas | Complica migrations sem ganho em escala de PME |
| Tabela `person` separada de `employee` | Se recontratação virar caso comum | Migração aditiva, não destrutiva |
| Histórico de cargo/departamento | Onda 2 | Mesmo padrão temporal de `employee_schedule` |
| `anomaly_flag`, features de ML | Onda 4 | Tabela isolada, sem FK de entrada — não afeta o schema atual |
| Usuário em múltiplas empresas | Se aparecer demanda real | Exigiria `user_account` sem `company_id` + tabela de vínculo |
| Notificações | Onda 3 | Tabela isolada |

---

## 10. Próximos passos

1. Modelagem das migrations Alembic na ordem: M1 → M2 → M3 → M4 → M5 → M6.
2. Seeder com permissões, papéis de sistema (Funcionário, Gestor, RH, Admin, Auditor) e
   tipos de ausência padrão.
3. Simulador de dados: 12 meses de batidas realistas para uma empresa de ~30 pessoas,
   incluindo turno noturno, feriados, esquecimentos e ausências — é o que permite testar
   apuração e fechamento de mês antes de existir usuário real.
