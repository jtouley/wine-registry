-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
-- The lake is append-only: when several lines share the key, the latest is the row.
select
    cast(photo_sha256 as VARCHAR) as photo_sha256,
    cast(photo_dhash as VARCHAR) as photo_dhash,
    cast(hf_blob_uri as VARCHAR) as hf_blob_uri,
    cast(media_type as VARCHAR) as media_type,
    cast(photo_role as VARCHAR) as photo_role,
    cast(extraction_status as VARCHAR) as extraction_status,
    cast(extracted_json as JSON) as extracted_json,
    cast(bottle_details as JSON) as bottle_details,
    cast(extraction_model as VARCHAR) as extraction_model,
    cast(near_duplicate_of as VARCHAR) as near_duplicate_of,
    cast(captured_at as TIMESTAMP) as captured_at,
    cast(captured_at_source as VARCHAR) as captured_at_source,
    cast(ingested_at as TIMESTAMP) as ingested_at
from read_parquet('{{ var("staged") }}/raw_bottle_photos.parquet')
qualify row_number() over (partition by photo_sha256 order by ingested_at desc) = 1
