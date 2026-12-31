db.shipments.createIndex({ trackingCode: 1 }, { unique: true });
db.shipments.createIndex({ customerId: 1 });
