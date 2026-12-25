# anotações, 11/12

- 14:00 o provedor de pagamento começou a responder 200 com `{"status": "FAILED"}` em toda cobrança
- os pedidos continuaram sendo criados e o cliente recebia o e-mail de confirmação, só que sem cobrar
- 14:50 suporte avisou no chat: cliente perguntando por que o pagamento não apareceu no cartão
- 15:05 Rafael achou no log do provedor. ele que tinha feito a integração e esqueceu de olhar o status
- 15:10 provedor voltou ao normal sozinho
- nenhum alerta tocou
- não sei quantos pedidos saíram sem cobrança
