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

-- Two names of one grape count once, at the first place and with both shares.
grapes as (
    select
        wine_id, grape_id, case when grape_id is null then name end as unknown_name, min(place) as place,
        arg_min(name, place) as name, sum(share) as share
    from named
    group by all
),

-- In the order of their shares when each has one, else as they were stated, but for one that is more than half: whatever
-- the others are, it is the largest.
in_order as (
    select
        *,
        row_number() over (
            partition by wine_id order by case when all_have_a_share or share > 50 then share end desc nulls last, place
        ) as rank
    from (select *, bool_and(share is not null) over (partition by wine_id) as all_have_a_share from grapes)
)

select
    wine_id,
    coalesce(list(grape_id order by rank) filter (where grape_id is not null), []) as grape_ids,
    list(name order by rank) filter (where grape_id is not null) as names,
    -- Beside grape_ids, as the names are; null when no share was stated of any of them.
    case when bool_or(share is not null and grape_id is not null)
        then list(share order by rank) filter (where grape_id is not null)
    end as shares,
    coalesce(list(unknown_name order by rank) filter (where unknown_name is not null), []) as unknown_names,
    any_value(unknown_name) filter (where rank = 1) as unknown_main,
    -- The grape, spelled as it was stated first, when it was the only one. Several describe a blend, also when they were
    -- stated in one text ("Shiraz, Grenache"): the name of a grape has letters only.
    case
        when count(name) = 1 and regexp_full_match(any_value(name), '[\p{L}\p{M} .''’-]+') then any_value(name)
    end as only_name
from in_order
group by wine_id
