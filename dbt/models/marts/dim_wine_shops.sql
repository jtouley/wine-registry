-- Shops that sell wine, from the stored release of Overture Maps places (config/shops.yaml says which columns are read).
with listed as (
    select
        shop_id,
        {{ clean("name") }} as name,
        case
            when category in ('beer_wine_spirits_store', 'liquor_store') then category
            when list_contains(other_categories, 'beer_wine_spirits_store') then 'beer_wine_spirits_store'
            when list_contains(other_categories, 'liquor_store') then 'liquor_store'
            else 'name'
        end as listed_as,
        {{ clean("address") }} as address,
        {{ clean("town") }} as town,
        -- The schema says ISO 3166-2, which is US-VT; the examples beside it say VT.
        nullif(regexp_extract(upper(trim(region)), '^(US-)?([A-Z]{2})$', 2), '') as state,
        nullif(regexp_extract(trim(postcode), '^([0-9]{5})(-?[0-9]{4})?$', 1), '') as zip,
        latitude,
        longitude,
        {{ clean("phone") }} as phone,
        case
            when starts_with(website, 'https://') or starts_with(website, 'http://') then {{ clean("website") }}
        end as website,
        coalesce(operating_status = 'open', false) as is_open_stated,
        confidence,
        release
    from {{ ref('wine_shops') }}
    -- What nobody states is taken for open, and is_open_stated says so.
    where is_a_shop and coalesce(operating_status, 'open') = 'open' and coalesce(confidence, 1) > 0
)

select
    shop_id,
    name,
    listed_as,
    address,
    town,
    state,
    zip,
    latitude,
    longitude,
    phone,
    website,
    bool_or(is_open_stated) over same_shop as is_open_stated,
    confidence,
    release
from listed
where name is not null and latitude is not null and longitude is not null
-- Two sources may each have the shop. A chain's shops in one ZIP code have different addresses.
window
    same_shop as (
        partition by {{ name_key("name") }}, {{ name_key("address") }}, coalesce(zip, {{ name_key("town") }})
    )
qualify row_number() over (same_shop order by confidence desc nulls last, shop_id asc) = 1
