# bug da cobrança

- entrou em produção na 1.8.0, em 24/11
- quando o provedor de pagamento responde 200 com `{"status": "FAILED"}`, o pedido é criado do mesmo jeito e o cliente não é cobrado
- descobrimos em 10/12, quando o financeiro bateu os números
- não sei quantos pedidos
