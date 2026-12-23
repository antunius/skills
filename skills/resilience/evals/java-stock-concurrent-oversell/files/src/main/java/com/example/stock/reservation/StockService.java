package com.example.stock.reservation;

import com.example.stock.product.Product;
import com.example.stock.product.ProductRepository;
import jakarta.persistence.EntityNotFoundException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class StockService {

    private final ProductRepository productRepository;

    public StockService(ProductRepository productRepository) {
        this.productRepository = productRepository;
    }

    @Transactional
    public int reserve(Long productId, int quantity) {
        Product product = productRepository.findById(productId)
                .orElseThrow(() -> new EntityNotFoundException("product " + productId));

        if (product.getQuantity() < quantity) {
            throw new InsufficientStockException(productId, product.getQuantity(), quantity);
        }

        product.setQuantity(product.getQuantity() - quantity);
        productRepository.save(product);
        return product.getQuantity();
    }
}
