-- Wines looked up on Vivino.
select * from {{ staged('vivino_wines') }}
