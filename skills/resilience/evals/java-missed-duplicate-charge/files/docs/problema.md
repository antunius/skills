# cobrança em dobro, 15/12

- 11:00 o gateway ficou lento, muitas chamadas passaram de 2 s
- 11:40 clientes reclamando de duas cobranças iguais no cartão, com um pedido só
- 12:10 gateway normalizou e parou
- cada par de cobranças tem menos de 5 s de diferença, então não é o cliente clicando de novo
- o gateway diz que respeita o Idempotency-Key e que recebeu chaves diferentes
- a auditoria da skill resilience foi feita em 02/12 e deu a idempotência do gateway como ok
