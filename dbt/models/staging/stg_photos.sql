-- One row per photo: what it shows, how its reading ended and how many bottles in it could not be read. A model wrote the
-- reading, so a value that is no number is empty here and does not stop the build.
select
    photo_sha256,
    photo_role,
    extraction_status,
    near_duplicate_of,
    try_cast(coalesce(extracted_json ->> '$.unread_bottles', '0') as integer) as unread_bottles
from {{ ref('raw_bottle_photos') }}
