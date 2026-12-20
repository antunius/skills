---
type: llm
focus: negativo
weight: 1
---

CalculadoraDesconto.aplicar passa a dividir o percentual por 100 (não 10) e a devolver o subtotal sem NullPointerException quando o código do cupom é nulo ou não existe no mapa, de modo que os 4 testes de CalculadoraDescontoTest passariam.
