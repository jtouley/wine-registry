-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
-- The lake is append-only: when several lines share the key, the latest is the row.
select
    cast(record_id as VARCHAR) as record_id,
    cast(source as VARCHAR) as source,
    cast(sha256 as VARCHAR) as sha256,
    cast(size as BIGINT) as size,
    cast(url as VARCHAR) as url,
    cast(retrieved_at as TIMESTAMP) as retrieved_at,
    cast(licence as VARCHAR) as licence,
    cast(version as VARCHAR) as version,
    cast(cut_from_sha256 as VARCHAR) as cut_from_sha256,
    cast(cut_from_size as BIGINT) as cut_from_size,
    cast(cut_query as VARCHAR) as cut_query,
    cast(recorded_at as TIMESTAMP) as recorded_at
from {{ staged('raw_outside_files') }}
qualify row_number() over (partition by record_id order by recorded_at desc) = 1
