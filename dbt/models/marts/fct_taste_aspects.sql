-- Every aspect of the latest reading of the remarks that count. `direction` says which way it moves the profile, `weight`
-- how much (config/recommendations.yaml, taste.profile); both are null for what says nothing about the person's own taste.
{% set weights = var("recommendations")["taste"]["profile"] %}
with latest as (
    select remark_id, arg_max(reading_id, recorded_at) as reading_id
    from {{ ref('raw_taste_readings') }}
    group by remark_id
),

aspects as (
    select
        a.aspect_id,
        r.remark_id,
        r.said_on,
        r.kind,
        r.words,
        r.occasion,
        r.meant_for,
        r.about_kind,
        case
            when r.about_kind = 'winery' then r.about[1]
            when r.about_kind is null then r.about_name
            when len(r.wine_ids) = 1 or r.any_vintage then w.display_name
        end as subject,
        case when r.about_kind = 'winery' and (a.aspect_kind <> 'whole' or a.term is null) then r.about[1] end as winery,
        -- What they said of another wine in the same breath is about none of these.
        case when a.aspect_kind = 'whole' and a.term is not null then [] else r.wine_ids end as wine_ids,
        a.aspect_kind,
        a.term,
        a.amount,
        coalesce(other.display_name, a.than) as than,
        other.wine_id as than_wine_id,
        a.feeling,
        a.strength,
        a.sureness,
        a.quote,
        a.recorded_at
    from {{ ref('raw_taste_readings') }} as a
    inner join latest as l on l.reading_id = a.reading_id
    inner join {{ ref('int_taste_remarks') }} as r on r.remark_id = a.remark_id
    left join {{ ref('int_wine_enriched') }} as w on w.wine_id = r.wine_ids[1]
    left join {{ ref('int_wine_enriched') }} as other on other.wine_id = a.than
    where a.aspect_kind <> 'nothing'
),

kinds as (
    select
        a.aspect_id,
        list(distinct w.wine_kind order by w.wine_kind) filter (where w.wine_kind is not null) as wine_kinds,
        list(distinct w.producer order by w.producer) filter (where w.producer <> '') as wineries
    from aspects as a, unnest(a.wine_ids) as i (wine_id)
    inner join {{ ref('int_taste_wines') }} as w on w.wine_id = i.wine_id
    group by a.aspect_id
),

-- A later favourite takes the place of the one before it, which stays strongly liked.
ranked as (
    select
        a.*,
        coalesce(k.wine_kinds, []) as wine_kinds,
        coalesce(k.wineries, case when a.winery is not null then [{{ normalise("a.winery") }}] end, []) as wineries,
        a.strength = 'favourite' and row_number() over (
            partition by a.strength, a.feeling, a.meant_for, a.aspect_kind, k.wine_kinds
            order by a.said_on desc, a.recorded_at desc, a.aspect_id
        ) > 1 as is_earlier_favourite
    from aspects as a
    left join kinds as k on k.aspect_id = a.aspect_id
),

pointed as (
    select
        *,
        case
            when meant_for <> 'themselves' or feeling = 'unsure' or aspect_kind in ('occasion', 'dish', 'other') then null
            when feeling = 'mixed' then 0
            -- Liked more or less than another wine: no word on either of the two alone.
            when aspect_kind = 'whole' and than is not null then case amount when 'a_lot' then 1 else -1 end
            -- "Not smoky enough" speaks for smoke.
            when (feeling = 'liked') = (amount is distinct from 'a_little') then 1
            else -1
        end as direction
    from ranked
)

select
    aspect_id,
    remark_id,
    said_on,
    kind,
    words,
    occasion,
    meant_for,
    about_kind,
    subject,
    wineries,
    wine_ids,
    wine_kinds,
    aspect_kind,
    term,
    amount,
    than,
    than_wine_id,
    feeling,
    strength,
    sureness,
    quote,
    is_earlier_favourite,
    direction::integer as direction,
    case when direction is not null then round(
        case case when is_earlier_favourite then 'strong' else strength end
            {% for value, weight in weights["strength"].items() %}when '{{ value }}' then {{ weight }} {% endfor %}
        end
        * case kind {% for value, weight in weights["kind"].items() %}when '{{ value }}' then {{ weight }} {% endfor %}end
        * case sureness {% for value, weight in weights["sureness"].items() %}when '{{ value }}' then {{ weight }} {% endfor %}end,
        3
    ) end::double as weight
from pointed
