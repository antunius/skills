-- Idempotency key para endpoints de efeito (POST/PATCH). Copie para src/main/resources/db/migration/
-- e renomeie para a próxima versão do Flyway/Liquibase do projeto.  -- AJUSTE
--
-- A PRIMARY KEY (scope, idem_key) é a trava: dois requests com a mesma chave não passam do insert ao mesmo
-- tempo. Nunca troque isso por "select ... e depois insert" (corrida).

create table idempotency_key (
    scope           varchar(100) not null,               -- endpoint/cliente: evita colisão de chaves entre operações
    idem_key        varchar(200) not null,               -- valor do header Idempotency-Key
    request_hash    char(64)     not null,               -- SHA-256 do payload canônico; mesma chave + outro payload = 422
    status          varchar(20)  not null check (status in ('IN_PROGRESS', 'DONE')),
    response_status integer,                             -- resposta guardada: o retry recebe exatamente a mesma
    response_body   text,
    locked_at       timestamptz,                         -- início do IN_PROGRESS; lease para recuperar após crash
    created_at      timestamptz  not null default now(),
    expires_at      timestamptz  not null,               -- TTL (ex.: 24 h); depois disso a chave pode ser reusada
    primary key (scope, idem_key)
);

create index ix_idempotency_key_expires_at on idempotency_key (expires_at);

-- Complemento obrigatório: unique de NEGÓCIO no efeito (a chave protege o retry; a constraint protege o domínio).
-- alter table cobranca add constraint uq_cobranca_pedido unique (pedido_id);   -- AJUSTE
