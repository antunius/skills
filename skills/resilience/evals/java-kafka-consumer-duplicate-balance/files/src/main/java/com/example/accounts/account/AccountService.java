package com.example.accounts.account;

import com.example.accounts.ledgerentry.LedgerEntryEvent;
import com.example.accounts.notification.NotificationClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class AccountService {

    private final AccountRepository accountRepository;
    private final NotificationClient notificationClient;

    public AccountService(AccountRepository accountRepository, NotificationClient notificationClient) {
        this.accountRepository = accountRepository;
        this.notificationClient = notificationClient;
    }

    @Transactional
    public void apply(LedgerEntryEvent event) {
        Account account = accountRepository.findById(event.accountId())
                .orElseThrow(() -> new IllegalStateException("account not found: " + event.accountId()));

        account.setBalance(account.getBalance().add(event.amount()));
        accountRepository.save(account);

        notificationClient.notifyMovement(account.getCustomerId(), event.amount());
    }
}
