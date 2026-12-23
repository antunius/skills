-- Saga orquestrada com estado persistido. Copie para db/migration e renomeie para a próxima versão.  -- AJUSTE
-- A saga nasce na MESMA transação do pedido (e do inbox, num consumer). Os passos remotos rodam depois.

create table saga (
    id               uuid         primary key,
    tipo             varchar(60)  not null,
    chave_negocio    varchar(100) not null,           -- ex.: pedidoId. Request ou evento repetido não abre outra saga
    status           varchar(20)  not null default 'EXECUTANDO'
        check (status in ('EXECUTANDO', 'COMPENSANDO', 'CONCLUIDA', 'COMPENSADA', 'INTERVENCAO')),
    status_anterior  varchar(20),                     -- para onde voltar quando alguém resolver a INTERVENCAO
    payload          jsonb        not null,
    cancelar         boolean      not null default false, -- pedido de cancelamento; vale só antes do ponto sem volta
    tentativas       integer      not null default 0,     -- do passo atual; zera a cada avanço
    proxima_em       timestamptz  not null default now(),
    prazo_em         timestamptz  not null,           -- passou do prazo antes do ponto sem volta: compensa
    lease_token      uuid,                            -- quem está executando; toda gravação confere o token
    lease_ate        timestamptz,
    ultimo_erro      text,
    criado_em        timestamptz  not null default now(),
    atualizado_em    timestamptz  not null default now(),
    unique (tipo, chave_negocio)
);

-- o que o worker lê a cada ciclo
create index ix_saga_pendentes on saga (proxima_em) where status in ('EXECUTANDO', 'COMPENSANDO');

create table saga_passo (
    saga_id       uuid        not null references saga (id) on delete cascade,
    passo         varchar(60) not null,
    -- INICIADO é gravado ANTES da chamada: depois de um crash ele significa "pode ter acontecido"
    status        varchar(20) not null check (status in ('INICIADO', 'CONCLUIDO', 'COMPENSADO')),
    resultado     text,                               -- ex.: id da cobrança, para os passos seguintes
    atualizado_em timestamptz not null default now(),
    primary key (saga_id, passo)
);

-- Alertas (skill observability):
--   select count(*) from saga where status = 'INTERVENCAO';                                         -- > 0: alguém precisa agir
--   select count(*) from saga where status in ('EXECUTANDO','COMPENSANDO') and prazo_em < now() - interval '5 minutes';
