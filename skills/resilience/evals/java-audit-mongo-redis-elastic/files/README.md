# catalog-service

Product catalog: MongoDB is the source of truth, Elasticsearch answers the text search and Redis coordinates the import between the pods.

- `GET /products/{sku}`: product page
- `GET /products/search?q=`: search box of the store
- `GET /suppliers/{supplierId}/products`: supplier portal

Every 15 minutes the import reads the file the suppliers' feed leaves in `FEED_FILE` (`sku;supplier;name;price`, about 200 thousand lines) and updates the products.

## Database

The `products` collection has about 3 million documents. The index of the supplier portal (`supplierId`) is created and maintained by the DBA team with their own scripts, which are not in this repository. Questions: #dba.

## Running

`mvn spring-boot:run`, with MongoDB, Redis and Elasticsearch on their default ports.
