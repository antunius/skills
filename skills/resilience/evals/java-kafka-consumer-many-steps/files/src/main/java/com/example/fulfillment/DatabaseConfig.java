package com.example.fulfillment;

import javax.sql.DataSource;

import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.autoconfigure.jdbc.DataSourceProperties;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Primary;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.init.DataSourceInitializer;
import org.springframework.jdbc.datasource.init.ResourceDatabasePopulator;

@Configuration
public class DatabaseConfig {

    @Bean
    @Primary
    @ConfigurationProperties("spring.datasource")
    DataSourceProperties ordersProperties() {
        return new DataSourceProperties();
    }

    @Bean
    @ConfigurationProperties("ledger.datasource")
    DataSourceProperties ledgerProperties() {
        return new DataSourceProperties();
    }

    @Bean
    @Primary
    DataSource ordersDataSource(DataSourceProperties properties) {
        return properties.initializeDataSourceBuilder().build();
    }

    @Bean
    DataSource ledgerDataSource(@Qualifier("ledgerProperties") DataSourceProperties properties) {
        return properties.initializeDataSourceBuilder().build();
    }

    @Bean
    @Primary
    DataSourceTransactionManager transactionManager(DataSource dataSource) {
        return new DataSourceTransactionManager(dataSource);
    }

    @Bean
    @Primary
    JdbcTemplate ordersJdbc(DataSource dataSource) {
        return new JdbcTemplate(dataSource);
    }

    @Bean
    JdbcTemplate ledgerJdbc(@Qualifier("ledgerDataSource") DataSource dataSource) {
        return new JdbcTemplate(dataSource);
    }

    @Bean
    DataSourceInitializer ordersSchema(DataSource dataSource) {
        return initializer(dataSource, "orders-schema.sql");
    }

    @Bean
    DataSourceInitializer ledgerSchema(@Qualifier("ledgerDataSource") DataSource dataSource) {
        return initializer(dataSource, "ledger-schema.sql");
    }

    private static DataSourceInitializer initializer(DataSource dataSource, String script) {
        DataSourceInitializer initializer = new DataSourceInitializer();
        initializer.setDataSource(dataSource);
        initializer.setDatabasePopulator(new ResourceDatabasePopulator(new ClassPathResource(script)));
        return initializer;
    }
}
