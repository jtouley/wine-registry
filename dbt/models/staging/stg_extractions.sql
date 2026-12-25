-- One row per label read from a photo, in the order they stand in it. not_wine says what another drink is, "cider"; it is
-- null for a wine, and in readings from before the question was asked. A vintage that is no number is empty.
with labels as (
    select
        photo_sha256,
        unnest(try_cast(extracted_json -> '$.labels' as json[])) as label,
        generate_subscripts(try_cast(extracted_json -> '$.labels' as json[]), 1) as label_number
    from {{ ref('raw_bottle_photos') }}
)

select
    photo_sha256,
    label_number,
    {{ clean("label ->> '$.producer'") }} as producer,
    {{ clean("label ->> '$.cuvee'") }} as cuvee,
    try_cast(label ->> '$.vintage' as integer) as vintage,
    {{ clean("label ->> '$.appellation_label'") }} as appellation_label,
    {{ clean("label ->> '$.not_wine'") }} as not_wine,
    label ->> '$.legibility' as legibility
from labels
