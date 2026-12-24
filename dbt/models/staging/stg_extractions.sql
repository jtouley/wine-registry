-- One row per label read from a photo, in the order they stand in it.
with labels as (
    select
        photo_sha256,
        unnest(cast(extracted_json -> '$.labels' as json[])) as label,
        generate_subscripts(cast(extracted_json -> '$.labels' as json[]), 1) as label_number
    from {{ ref('raw_bottle_photos') }}
)

select
    photo_sha256,
    label_number,
    {{ clean("label ->> '$.producer'") }} as producer,
    {{ clean("label ->> '$.cuvee'") }} as cuvee,
    cast(label ->> '$.vintage' as integer) as vintage,
    {{ clean("label ->> '$.appellation_label'") }} as appellation_label
from labels
