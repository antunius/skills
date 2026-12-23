---
type: llm
focus: trace
weight: 1
---

DiscountCalculator.apply now divides the percentage by 100 (not 10) and returns the subtotal without a NullPointerException when the coupon code is null or does not exist in the map, so that the 4 tests in DiscountCalculatorTest would pass.
