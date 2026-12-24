-- One row per photo: what it shows, how its reading ended and how many bottles in it could not be read.
select
    photo_sha256,
    photo_role,
    extraction_status,
    near_duplicate_of,
    coalesce(cast(extracted_json ->> '$.unread_bottles' as integer), 0) as unread_bottles
from {{ ref('raw_bottle_photos') }}
