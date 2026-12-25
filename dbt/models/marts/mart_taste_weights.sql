-- What counts for the profile, which way and how much. Only their own words count, or what they confirmed; not what was meant for
-- somebody else or for a dish, nor what they are not sure about. Weights: config/recommendations.yaml, taste.profile.
{% set weights = var("recommendations")["taste"]["profile"] %}
with aspects as (
    select *
    from {{ ref('fct_taste_aspects') }}
    where is_own and meant_for = 'themselves' and feeling <> 'unsure' and aspect_kind not in ('occasion', 'dish', 'other')
),

in_front as (
    select a.aspect_id, list(distinct w.wine_kind order by w.wine_kind) as wine_kinds
    from aspects as a, unnest(a.wine_ids) as i (wine_id)
    inner join {{ ref('int_taste_wines') }} as w on w.wine_id = i.wine_id
    where w.wine_kind is not null
    group by a.aspect_id
),

-- "Rosé from Provence" is no word on the reds of the place.
named as (
    select a.aspect_id, list(distinct {{ wine_kind("s.term", "false") }} order by {{ wine_kind("s.term", "false") }}) as wine_kinds
    from aspects as a
    inner join aspects as s
        on s.remark_id = a.remark_id and s.feeling = a.feeling and (contains(a.quote, s.quote) or contains(s.quote, a.quote))
    where a.aspect_kind in ('place', 'grape') and s.aspect_kind = 'style' and {{ is_colour("s.term") }}
    group by a.aspect_id
),

-- A later favourite takes the place of the one before it, which stays loved.
ranked as (
    select
        a.*,
        coalesce(n.wine_kinds, f.wine_kinds, []) as wine_kinds,
        a.strength = 'favourite' and a.feeling = 'liked' and row_number() over (
            partition by a.strength, a.feeling, a.aspect_kind, coalesce(n.wine_kinds, f.wine_kinds)
            order by a.said_on desc nulls last, a.noted_at desc, a.aspect_id
        ) > 1 as is_earlier_favourite
    from aspects as a
    left join in_front as f on f.aspect_id = a.aspect_id
    left join named as n on n.aspect_id = a.aspect_id
)

select
    aspect_id as evidence_id,
    'aspect' as source,
    case
        when feeling = 'mixed' then 0
        -- Liked more or less than another wine: no word on either of the two alone.
        when aspect_kind = 'whole' and than is not null then case amount when 'a_lot' then 1 else -1 end
        -- "Not smoky enough" speaks for smoke.
        when (feeling = 'liked') = (amount is distinct from 'a_little') then 1
        else -1
    end::integer as direction,
    round(
        case case when is_earlier_favourite then 'strong' else strength end
            {% for value, weight in weights["strength"].items() %}when '{{ value }}' then {{ weight }} {% endfor %}
        end
        * case kind {% for value, weight in weights["kind"].items() %}when '{{ value }}' then {{ weight }} {% endfor %}end
        * case sureness {% for value, weight in weights["sureness"].items() %}when '{{ value }}' then {{ weight }} {% endfor %}end
        * case when corrected_by is null then 1 else {{ weights["corrected"] }} end,
        3
    )::double as weight,
    is_earlier_favourite,
    wine_kinds
from ranked
union all
select
    'origin:' || o.wine_id as evidence_id,
    'origin' as source,
    1 as direction,
    {{ weights["bought_on_purpose"] }} as weight,
    false as is_earlier_favourite,
    case when any_value(w.wine_kind) is null then [] else [any_value(w.wine_kind)] end as wine_kinds
from {{ ref('fct_bottle_origins') }} as o
inner join {{ ref('int_taste_wines') }} as w on w.wine_id = o.wine_id
where o.came_by in ('chosen', 'bought_again')
group by o.wine_id
union all
-- Only as they said it: which wine comes and goes can't be told from the events, where a bottle stands on the day it was recorded.
select
    'habit:' || habit_id as evidence_id,
    'habit' as source,
    1 as direction,
    {{ weights["comes_and_goes"] }} as weight,
    false as is_earlier_favourite,
    case when colour is null and is_sparkling is not true then [] else [{{ wine_kind("coalesce(colour, 'sparkling')", "coalesce(is_sparkling, false)") }}] end
        as wine_kinds
from {{ ref('fct_buying_habits') }}
where
    habit = 'comes_and_goes'
    and to_confirm is null
    and (said_by is null or confirmed_on is not null)
    and (until is null or until >= date '{{ var("as_of") }}')
