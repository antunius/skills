package com.example.billing;

import java.time.LocalDate;
import java.util.List;
import org.springframework.data.jpa.repository.JpaRepository;

public interface InvoiceRepository extends JpaRepository<Invoice, Long> {

    List<Invoice> findByStatusAndDueDateLessThanEqual(Invoice.Status status, LocalDate date);
}
