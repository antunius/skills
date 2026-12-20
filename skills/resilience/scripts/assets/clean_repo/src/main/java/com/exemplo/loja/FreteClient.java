package com.exemplo.loja;

import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;

@FeignClient(name = "frete", url = "${frete.url}")
public interface FreteClient {
    @GetMapping("/cotacoes/{cep}")
    Cotacao cotar(@PathVariable("cep") String cep);
}
