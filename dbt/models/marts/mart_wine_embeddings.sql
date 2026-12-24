-- A view: the vectors are large and only pass through. Parquet hands them back as lists.
{{ config(materialized='view') }}
select
    text_sha,
    embedding::float[256] as embedding,
    embedding_model
from {{ staged('embeddings') }}
