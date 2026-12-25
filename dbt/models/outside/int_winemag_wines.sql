-- The wines of the Wine Enthusiast reviews. The set joins two collections, and most wines of the older one, which has no
-- titles, are also in the newer: of the reviews with the same words about the same wine one with a title is kept.
select
    'winemag:' || {{ hash_of(["winery", "designation", "variety", "province", "region_1", "note_text"]) }} as reference_id,
    'winemag' as corpus,
    {{ tidy("coalesce(title, concat_ws(' ', winery, designation, variety, '(' || region_1 || ')'))") }} as title,
    {{ tidy("winery") }} as producer,
    -- The site writes titles as "<winery> <vintage> <name>". A year anywhere else belongs to a name ("Block 1910").
    try_cast(regexp_extract(substr(title, length(winery) + 1), '^ *((19|20)[0-9][0-9])\b', 1) as integer) as vintage,
    {{ tidy("variety") }} as variety,
    {{ tidy("country") }} as country,
    {{ tidy("province") }} as region,
    {{ tidy("region_1") }} as appellation_label,
    price_usd,
    cast(points as double) as rating,
    {{ tidy("note_text") }} as note_text
from {{ ref('int_winemag') }}
qualify row_number() over (
    partition by winery, designation, variety, province, region_1, note_text
    order by title is null, title, price_usd, points, country
) = 1
