-- The grapes stated for each wine: ids of ontology/grapes.yaml, the main one first, and the names it does not know. A name
-- the photo cut short counts when it can only be one grape, as in ontology.grape_id. Two names of one grape count once, at
-- the first place and with both shares.
with grapes as (
    select
        f.wine_id,
        coalesce(g.grape_id, g.cut_grape_id) as known_as,
        case when coalesce(g.grape_id, g.cut_grape_id) is null then {{ clean("s.name") }} end as unknown_name,
        min(s.place) as place,
        arg_min({{ clean("s.name") }}, (s.place, {{ clean("s.name") }})) as name,
        {{ whole_share("f.grape_shares[s.place]") }} as share,
        -- In the order of their shares when each has one. Else a share counts when it is more than is left to 100: then no
        -- grape without a share can be larger. The others follow as they were stated.
        case
            when count(*) over of_wine = count(share) over of_wine or share > 100 - sum(share) over of_wine then share
        end as weight
    from {{ ref('int_wine_facts') }} as f
    cross join unnest(f.grapes) with ordinality as s (name, place)
    left join {{ ref('int_grape_spellings') }} as g on s.name = g.name
    group by f.wine_id, known_as, unknown_name
    window of_wine as (partition by f.wine_id)
)

select
    wine_id,
    coalesce(
        list(known_as order by weight desc nulls last, place asc, known_as asc) filter (where known_as is not null), []
    ) as grape_ids,
    -- Beside grape_ids; null when no share was stated of any of them.
    case
        when bool_or(share is not null and known_as is not null)
            then
                list(share order by weight desc nulls last, place asc, known_as asc, unknown_name asc)
                filter (where known_as is not null)
    end as shares,
    coalesce(
        list(unknown_name order by weight desc nulls last, place asc, unknown_name asc)
        filter (where unknown_name is not null),
        []
    ) as unknown_names,
    -- All of them, known or not; place is the one they were stated in.
    list(
        { 'grape_id': known_as, 'name': name, 'share': share, 'place': place }
        order by weight desc nulls last, place asc, known_as asc, unknown_name asc
    ) as stated,
    -- The grape, spelled as it was stated first, when it was the only one. Several describe a blend, also when they were
    -- stated in one text with a sign between them ("Shiraz, Grenache"): the name of a grape has letters only.
    case when count(name) = 1 and regexp_full_match(min(name), '[\p{L}\p{M} .·''’-]+') then min(name) end as only_name
from grapes
group by wine_id
