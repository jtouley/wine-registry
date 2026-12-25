-- The grapes stated for each wine: ids of ontology/grapes.yaml, the main one first, and the names it does not know. A name
-- the photo cut short counts when it can only be one grape, as in ontology.grape_id.
with stated as (
    select wine_id, unnest(grapes) as name, generate_subscripts(grapes, 1) as place, grape_shares[place] as share
    from {{ ref('int_wine_claims') }}
),

named as (
    select s.wine_id, coalesce(g.grape_id, c.grape_id) as grape_id, {{ clean("s.name") }} as name, s.place, s.share
    from stated as s
    left join {{ staged('ontology_grape_names') }} as g on g.name_norm = {{ normalise("s.name") }}
    left join {{ staged('ontology_cut_grape_names') }} as c on g.grape_id is null and c.name_norm = {{ normalise("s.name") }}
),

-- Two names of one grape count once, at the first place and with both shares. When one of them has none, how much there is
-- of the grape is not known.
grapes as (
    select
        wine_id, grape_id, case when grape_id is null then name end as unknown_name, min(place) as place,
        arg_min(name, place) as name, case when count(share) = count(*) then sum(share) end as share
    from named
    group by all
),

-- In the order of their shares when each has one. Else a share counts when it is more than is left to 100: then no grape
-- without a share can be larger. The others follow as they were stated.
in_order as (
    select
        *,
        row_number() over (partition by wine_id order by case when share > at_most_left then share end desc nulls last, place)
            as rank
    from (
        select
            *,
            case when count(*) over of_wine > count(share) over of_wine then 100 - coalesce(sum(share) over of_wine, 0) else 0 end
                as at_most_left
        from grapes
        window of_wine as (partition by wine_id)
    )
)

select
    wine_id,
    coalesce(list(grape_id order by rank) filter (where grape_id is not null), []) as grape_ids,
    -- Beside grape_ids; null when no share was stated of any of them.
    case when bool_or(share is not null and grape_id is not null)
        then list(share order by rank) filter (where grape_id is not null)
    end as shares,
    coalesce(list(unknown_name order by rank) filter (where unknown_name is not null), []) as unknown_names,
    -- All of them, known or not; place is the one they were stated in.
    list({'grape_id': grape_id, 'name': name, 'share': share, 'place': place} order by rank) as stated,
    -- The grape, spelled as it was stated first, when it was the only one. Several describe a blend, also when they were
    -- stated in one text with a sign between them ("Shiraz, Grenache"): the name of a grape has letters only.
    case
        when count(name) = 1 and regexp_full_match(any_value(name), '[\p{L}\p{M} .·''’-]+') then any_value(name)
    end as only_name
from in_order
group by wine_id
