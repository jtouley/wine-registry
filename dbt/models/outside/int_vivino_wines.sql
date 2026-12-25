-- The still wines seen in the stored Vivino lookups (config/vivino.yaml), less the cellar's own. Of the vintages of one
-- wine one with a taste, a price and the latest year is kept.
with source as (select * from {{ staged('vivino_wines') }})

select
    'vivino:' || vivino_key as reference_id,
    'vivino' as corpus,
    {{ tidy("concat_ws(' ', case when not starts_with(name, producer) then producer end, name, vintage)") }} as title,
    {{ tidy("producer") }} as producer,
    vintage,
    -- As for X-Wines: a blend is written as a blend, because the order of the grapes says nothing about their share.
    {{ tidy("case when len(grapes) = 1 then grapes[1]"
        ~ " when len(grapes) > 1 then upper(wine_type[1]) || wine_type[2:] || ' Blend' end") }} as variety,
    {{ tidy("country") }} as country,
    {{ tidy("region") }} as region,
    {{ tidy("region") }} as appellation_label,
    price_usd,
    rating,
    abv,
    {{ tidy("flavour_text") }} as note_text,
    acidity,
    body,
    tannin,
    wine_type as colour
from source
where wine_type in ('red', 'white', 'rose')
    and vivino_wine_id not in (select vivino_wine_id from source where wine_id is not null)
qualify row_number() over (
    partition by vivino_wine_id
    order by flavour_text is null, price_usd is null, vintage desc nulls last, vivino_key
) = 1
