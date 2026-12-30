package com.example.store;

import org.springframework.data.jpa.repository.JpaRepository;

public interface CustomerRepository extends JpaRepository<Customer, Long> {
    // RES-DB-03: no index on customer.email, each sign-up reads the whole table
    boolean existsByEmail(String email);
}
