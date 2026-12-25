-- What everything that counts (mart_taste_weights) says about axes, places, grapes, styles, wineries and wines. `push` is which
-- way and how far. `is_said` tells what the person said from what is inferred.
-- A wine they judged speaks for itself, its winery and wines that taste like it. It says nothing of its place, its grape or its
-- colour: who was let down by one wine of a place may love the place. Where they gave a reason, the reason speaks, and not all
-- else that the wine is.
{% set weights = var("recommendations")["taste"]["profile"] %}
with aspects as (
    select a.*, w.evidence_id, w.direction, w.weight, w.wine_kinds
    from {{ ref('fct_taste_aspects') }} as a
    inner join {{ ref('mart_taste_weights') }} as w on w.evidence_id = a.aspect_id
    where w.weight > 0
),

-- What was good or bad about a wine, by their latest word on it. One without a term of the ontology is a reason all the same.
reasons as (
    select i.wine_id, a.aspect_kind, a.term, case a.feeling when 'liked' then 1 else -1 end as direction
    from {{ ref('fct_taste_aspects') }} as a, unnest(a.wine_ids) as i (wine_id)
    where
        a.is_own
        and a.meant_for = 'themselves'
        and a.feeling in ('liked', 'disliked')
        and a.corrected_by is null
        and (a.aspect_kind in ('axis', 'word', 'other') or (a.aspect_kind = 'style' and not {{ is_colour("a.term") }}))
),

axes_told as (
    select distinct r.wine_id, t.term
    from reasons as r
    inner join {{ staged('taste_words') }} as t on t.about = 'axis' and t.word = r.term and t.is_axis = (r.aspect_kind = 'axis')
    where r.aspect_kind in ('axis', 'word')
),

judged as (
    select a.evidence_id, i.wine_id, a.direction, a.weight, len(a.wine_ids) as among, true as is_said
    from aspects as a, unnest(a.wine_ids) as i (wine_id)
    where a.aspect_kind = 'whole' and a.than is null
    union all
    select evidence_id, evidence_id[8:], direction, weight, 1, false from {{ ref('mart_taste_weights') }} where source = 'origin'
),

wines as (
    select j.*, w.* exclude (wine_id)
    from judged as j
    inner join {{ ref('int_taste_wines') }} as w on w.wine_id = j.wine_id
),

compared as (
    select a.evidence_id, w.wine_id, a.direction, a.weight, w.wine_kind, w.distance, other.distance as other_distance
    from aspects as a
    inner join {{ ref('int_taste_wines') }} as w on w.wine_id = a.wine_ids[1]
    inner join {{ ref('int_taste_wines') }} as other on other.wine_id = a.than_wine_id and other.wine_kind = w.wine_kind
    where a.aspect_kind = 'whole' and len(a.wine_ids) = 1 and w.wine_id not in (select wine_id from reasons)
),

made as (
    select scope, scope_id, list(distinct {{ wine_kind("colour", "is_sparkling") }}) as kinds
    from {{ staged('ontology_styles') }}
    group by scope, scope_id
),

-- What is said of a thing and not of a wine; `is_said` is false for a habit.
said as (
    select evidence_id, aspect_kind as about, term, direction, weight, wine_kinds, true as is_said
    from aspects
    where aspect_kind in ('grape', 'place')
    union all
    select w.evidence_id, t.about, t.term, w.direction, w.weight, w.wine_kinds, false
    from {{ ref('mart_taste_weights') }} as w
    inner join {{ ref('fct_buying_habits') }} as h on h.habit_id = w.evidence_id[7:]
    cross join lateral (values ('place', h.place), ('grape', h.grape)) as t (about, term)
    where w.source = 'habit' and t.term is not null
),

-- A place or a grape is meant for the kind of wine they had in front of them or named, if it makes that; else for all it makes.
spoken as (
    select
        s.* exclude (wine_kinds),
        unnest(
            case
                when len(coalesce(m.kinds, [])) = 0 then case when len(s.wine_kinds) > 0 then s.wine_kinds else ['red', 'white', 'other'] end
                when list_has_any(m.kinds, s.wine_kinds) then list_intersect(m.kinds, s.wine_kinds)
                else m.kinds
            end
        ) as wine_kind
    from said as s
    left join made as m on m.scope = case s.about when 'grape' then 'grape' else 'appellation' end and m.scope_id = s.term
),

-- A grape or a place is taken for its typical wine.
typical as (
    select
        a.evidence_id,
        a.direction,
        a.weight * {{ weights["typical_wine"] }} as weight,
        a.wine_kind,
        s.text_sha,
        {{ distance("s", "t") }} as distance
    from spoken as a
    inner join {{ staged('ontology_styles') }} as s
        on s.scope = case a.about when 'grape' then 'grape' else 'appellation' end
        and s.scope_id = a.term
        and {{ wine_kind("s.colour", "s.is_sparkling") }} = a.wine_kind
    inner join {{ ref('int_taste_typical') }} as t on t.wine_kind = a.wine_kind
),

vectors as (
    select evidence_id, wine_id, wine_kind, weight / among as weight, list_transform(distance, lambda d: d * direction) as pushes
    from wines as w
    where
        distance is not null
        and not exists (select 1 from reasons as r where r.wine_id = w.wine_id and r.direction = w.direction)
    union all
    select
        evidence_id, wine_id, wine_kind, weight, list_transform(list_zip(distance, other_distance), lambda d: (d[1] - d[2]) * direction)
    from compared
    where distance is not null and other_distance is not null
    union all
    select evidence_id, null, wine_kind, weight, list_transform(distance, lambda d: d * direction)
    from typical
    where distance is not null
),

-- "Not crisp enough" about a wine says that it lacked something. That they look for it follows from that and is inferred.
words as (
    select
        evidence_id,
        aspect_kind,
        term,
        direction,
        weight,
        case when len(wine_kinds) > 0 then wine_kinds else ['red', 'white', 'other'] end as wine_kinds,
        feeling = 'liked' or direction < 0 or len(wine_ids) = 0 as is_said
    from aspects
    where aspect_kind in ('axis', 'word', 'style')
),

wineries as (
    select evidence_id, producer, wine_kind, direction, max(weight) as weight, false as is_said
    from wines
    where producer <> '' and wine_kind is not null
    group by evidence_id, producer, wine_kind, direction
    union all
    select evidence_id, wineries[1], unnest(['red', 'white', 'other']), direction, weight, true
    from aspects
    where aspect_kind = 'whole' and about_kind = 'winery' and than is null and wineries <> []
)

select
    v.evidence_id,
    'axis' as about,
    [{% for axis in axes() %}'{{ axis }}'{{ ", " if not loop.last }}{% endfor %}][n.axis] as term,
    v.wine_kind,
    v.pushes[n.axis]::double as push,
    v.weight::double as weight,
    false as is_said
from vectors as v
cross join range(1, 8) as n (axis)
left join axes_told as told
    on told.wine_id = v.wine_id and told.term = [{% for axis in axes() %}'{{ axis }}'{{ ", " if not loop.last }}{% endfor %}][n.axis]
where told.term is null
union all
select w.evidence_id, 'axis', t.term, unnest(w.wine_kinds), w.direction * t.share, w.weight, t.is_axis and w.is_said
from words as w
inner join {{ staged('taste_words') }} as t on t.about = 'axis' and t.is_axis = (w.aspect_kind = 'axis') and t.word = w.term
where w.aspect_kind in ('axis', 'word')
union all
-- No wine on record has a number for these, so nothing is ranked by them.
select w.evidence_id, 'quality', t.term, null, w.direction * t.share, w.weight, false
from words as w
inner join {{ staged('taste_words') }} as t on t.about = 'quality' and t.word = w.term
where w.aspect_kind = 'word'
union all
select evidence_id, aspect_kind, term, null, direction, weight, is_said from words where aspect_kind in ('word', 'style')
union all
select evidence_id, about, term, wine_kind, direction, weight, is_said from spoken
union all
select evidence_id, 'winery', producer, wine_kind, direction, weight, is_said from wineries
union all
select evidence_id, 'wine', wine_id, wine_kind, direction, weight, is_said from wines
union all
-- The style in words, for its embedding.
select evidence_id, 'notes', style_text_sha, wine_kind, direction, weight / among, false
from wines
where style_text_sha is not null and wine_kind is not null
union all
select evidence_id, 'notes', text_sha, wine_kind, direction, weight, false from typical where text_sha is not null
