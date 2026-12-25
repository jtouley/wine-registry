-- What every aspect says about axes, places, grapes, styles, wineries and wines. `push` is which way and how far, `weight`
-- how much it counts. `is_said` tells what the person said from what is inferred: who likes a wine has said nothing about
-- its acidity or its grape. A wine they chose or bought again on purpose, by their own words, counts a little as liked.
-- Reds, whites and the rest are apart: who loves a white of a place has said nothing about its reds.
{% set weights = var("recommendations")["taste"]["profile"] %}
with aspects as (
    select
        *,
        case when about_kind = 'winery' and aspect_kind = 'whole' and than is null then wineries[1] end as winery
    from {{ ref('fct_taste_aspects') }}
    where weight > 0
),

-- Wines that were liked or not as a whole. What was said of a winery is shared by its wines.
judged as (
    select
        a.aspect_id,
        i.wine_id,
        a.direction,
        a.weight * case when a.winery is null then 1 else {{ weights["typical_wine"] }} end / len(a.wine_ids) as weight,
        a.winery is null as is_said,
        a.winery is not null as of_winery
    from aspects as a, unnest(a.wine_ids) as i (wine_id)
    where a.aspect_kind = 'whole' and a.than is null
    union all
    select
        'origin:' || wine_id as aspect_id,
        wine_id,
        1 as direction,
        {{ weights["bought_on_purpose"] }} as weight,
        false as is_said,
        false as of_winery
    from {{ ref('fct_bottle_origins') }}
    where came_by in ('chosen', 'bought_again')
    group by wine_id
),

wines as (
    select j.*, w.* exclude (wine_id)
    from judged as j
    inner join {{ ref('int_taste_wines') }} as w on w.wine_id = j.wine_id
),

compared as (
    select a.aspect_id, a.direction, a.weight, w.wine_kind, w.distance, other.distance as other_distance
    from aspects as a, unnest(a.wine_ids) as i (wine_id)
    inner join {{ ref('int_taste_wines') }} as w on w.wine_id = i.wine_id
    inner join {{ ref('int_taste_wines') }} as other on other.wine_id = a.than_wine_id and other.wine_kind = w.wine_kind
    where a.aspect_kind = 'whole' and len(a.wine_ids) = 1
),

-- What a thing is said of: the kind of wine they had in front of them, else every kind it is made in, else all.
spoken as (
    select
        a.aspect_id,
        a.aspect_kind,
        a.term,
        a.winery,
        a.direction,
        a.weight,
        unnest(
            case
                when len(a.wine_kinds) > 0 then a.wine_kinds
                when len(m.kinds) > 0 then m.kinds
                else ['red', 'white', 'other']
            end
        ) as wine_kind
    from aspects as a
    left join (
        select scope, scope_id, list(distinct {{ wine_kind("colour", "is_sparkling") }}) as kinds
        from {{ staged('ontology_styles') }}
        group by scope, scope_id
    ) as m on m.scope = case a.aspect_kind when 'grape' then 'grape' when 'place' then 'appellation' end and m.scope_id = a.term
    where a.aspect_kind in ('axis', 'word', 'grape', 'place') or a.winery is not null
),

-- A grape or a place is taken for its typical wine.
typical as (
    select
        a.aspect_id,
        a.direction,
        a.weight * {{ weights["typical_wine"] }} as weight,
        a.wine_kind,
        s.text_sha,
        {{ distance("s", "t") }} as distance
    from spoken as a
    inner join {{ staged('ontology_styles') }} as s
        on s.scope = case a.aspect_kind when 'grape' then 'grape' when 'place' then 'appellation' end
        and s.scope_id = a.term
        and {{ wine_kind("s.colour", "s.is_sparkling") }} = a.wine_kind
    inner join {{ ref('int_taste_typical') }} as t on t.wine_kind = a.wine_kind
),

vectors as (
    select aspect_id, wine_kind, weight, list_transform(distance, lambda d: d * direction) as pushes
    from wines
    where distance is not null
    union all
    select aspect_id, wine_kind, weight, list_transform(list_zip(distance, other_distance), lambda d: (d[1] - d[2]) * direction)
    from compared
    where distance is not null and other_distance is not null
    union all
    select aspect_id, wine_kind, weight, list_transform(distance, lambda d: d * direction)
    from typical
    where distance is not null
)

select
    v.aspect_id,
    'axis' as about,
    [{% for axis in axes() %}'{{ axis }}'{{ ", " if not loop.last }}{% endfor %}][n.axis] as term,
    v.wine_kind,
    v.pushes[n.axis]::double as push,
    v.weight::double as weight,
    false as is_said
from vectors as v, range(1, 8) as n (axis)
union all
select a.aspect_id, 'axis', w.axis, a.wine_kind, a.direction * w.share, a.weight, w.is_axis
from spoken as a
inner join {{ staged('taste_words') }} as w on w.is_axis = (a.aspect_kind = 'axis') and w.term = a.term
where a.aspect_kind in ('axis', 'word')
union all
select aspect_id, aspect_kind, term, null, direction, weight, true from aspects where aspect_kind in ('word', 'style')
union all
select aspect_id, aspect_kind, term, wine_kind, direction, weight, true from spoken where aspect_kind in ('grape', 'place')
union all
select aspect_id, 'winery', winery, wine_kind, direction, weight, true from spoken where aspect_kind = 'whole'
union all
select aspect_id, 'winery', producer, wine_kind, direction, sum(weight), false
from wines
where producer <> '' and not of_winery and wine_kind is not null
group by all
union all
select aspect_id, 'wine', wine_id, wine_kind, direction, weight, is_said from wines
union all
select aspect_id, 'grape', grape_id, wine_kind, direction, weight, false from wines where grape_id is not null and wine_kind is not null
union all
select aspect_id, 'place', appellation_id, wine_kind, direction, weight, false
from wines
where appellation_id is not null and wine_kind is not null
union all
select aspect_id, 'style', wine_kind, null, direction, weight, false from wines where wine_kind <> 'other'
union all
-- The style in words, for its embedding.
select aspect_id, 'notes', style_text_sha, wine_kind, direction, weight, false from wines where style_text_sha is not null
union all
select aspect_id, 'notes', text_sha, wine_kind, direction, weight, false from typical where text_sha is not null
