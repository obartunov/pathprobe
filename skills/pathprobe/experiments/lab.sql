-- Optional fixture only for a new disposable lab database with PathProbe installed.
-- Derived from PathProbe examples 01 and 05. No existing objects are dropped.
BEGIN;
CREATE TABLE ex1_customers (id int PRIMARY KEY, region int);
CREATE TABLE ex1_orders (id int PRIMARY KEY, customer_id int, amount int);
INSERT INTO ex1_customers SELECT g, g % 10 FROM generate_series(1,1000) g;
INSERT INTO ex1_orders SELECT g, g % 1000 + 1, g % 97 FROM generate_series(1,20000) g;
CREATE INDEX ex1_orders_customer_idx ON ex1_orders (customer_id);
CREATE TABLE ex5_h (id int PRIMARY KEY, a int, b int, pad text);
INSERT INTO ex5_h SELECT g, g % 1000, g % 50, repeat('x',40) FROM generate_series(1,20000) g;
ANALYZE ex1_customers, ex1_orders, ex5_h;
COMMIT;
