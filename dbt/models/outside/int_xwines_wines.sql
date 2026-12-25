-- The still wines of X-Wines. The tables can't say that a wine is sparkling or fortified, and would describe it by its
-- grape. Of the wines of one name, winery, region and type the one rated most is kept.
with ratings as (
    select wine_id, sum(rating * ratings) / sum(ratings) as rating, sum(ratings) as ratings
    from {{ ref('int_xwines_ratings') }}
    group by wine_id
)

select
    'xwines:' || wine_id as reference_id,
    'xwines' as corpus,
    {{ tidy("concat_ws(' ', case when not starts_with(wine_name, winery_name) then winery_name end, wine_name)") }} as title,
    {{ tidy("winery_name") }} as producer,
    -- One grape is given by name; a blend by the name of the blend, else as "Red Blend", as winemag writes it.
    {{ tidy("case when elaborate = 'Assemblage/Blend' then wine_type || ' Blend'"
        ~ " when starts_with(elaborate, 'Assemblage/') then substr(elaborate, 12)"
        ~ " else regexp_extract(grapes, $$^\\[['\"](.+?)['\"][,\\]]$$, 1) end") }} as variety,
    {{ tidy("country") }} as country,
    {{ tidy("region_name") }} as region,
    {{ tidy("region_name") }} as appellation_label,
    ratings.rating,
    abv,
    case wine_type when 'Red' then 'red' when 'White' then 'white' when 'Rosé' then 'rose' end as colour
from {{ ref('int_xwines') }}
left join ratings using (wine_id)
where wine_type in ('Red', 'White', 'Rosé')
qualify row_number() over (
    partition by wine_name, winery_name, region_name, wine_type order by ratings.ratings desc, wine_id
) = 1
