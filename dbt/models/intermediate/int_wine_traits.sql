-- Colour, sparkling or still, grapes and soils of every wine: what was stated, else what its label says, else what its
-- appellation implies: its usual grapes only where its rules prescribe grapes, and never for a stated one that the
-- ontology does not know. A colour on a page that was read comes after all that the label tells. For the colour the grapes
-- come after that, when they share a colour and the appellation makes such a wine: Champagne is made of black grapes too, and
-- so is the rosé of Provence. When nothing tells it and no grape is on record, the colour that the outside wines make likely
-- is taken (int_likely_colours), and said to be likely; mart_review_queue still asks for it. ontology.style() in Python reads the appellation and the grapes alike.
-- A wine whose appellation does not resolve is here too, with a null appellation_id.
with placed as (
    select
        c.wine_id,
        n.appellation_id,
        c.colour as stated_colour,
        c.colour_on_a_page,
        c.has_grapes_of_a_page,
        c.is_sparkling as stated_sparkling,
        ' ' || coalesce({{ normalise("c.appellation_label") }}, '') || ' ' as label,
        ' ' || {{ normalise("concat_ws(' ', c.cuvee, c.classification)") }} || ' ' as cuvee,
        {{ spaced_words("concat_ws(' ', c.appellation_label, c.cuvee, c.classification)") }} as title,
        coalesce(n.colours, []) as node_colours,
        coalesce(g.grape_ids, []) as stated_grapes,
        coalesce(g.unknown_names, []) as unknown_grapes,
        case when unknown_grapes = [] and n.prescribed_grapes <> [] then n.grapes else [] end as node_grapes,
        case when c.soil is not null then [c.soil] else coalesce(n.soils, []) end as soils
    from {{ ref('int_wine_facts') }} as c
    left join {{ ref('int_wine_appellations') }} as r on r.wine_id = c.wine_id
    left join {{ ref('dim_appellations') }} as n on n.appellation_id = r.appellation_id
    left join {{ ref('int_wine_grapes') }} as g on g.wine_id = c.wine_id
),

-- What the words of the label tell. Behind the name of the place a colour word is the colour. In a cuvée it can be part
-- of a name, so there it counts alone, or when the place makes that colour ("Clos Blanc" of a place for red is red).
told as (
    select
        p.wine_id,
        list(distinct w.colour) filter (where contains(p.label, w.word) or p.cuvee = w.word) as label_colours,
        list(distinct w.colour) filter (
            where contains(p.cuvee, w.word) and (p.node_colours = [] or list_contains(p.node_colours, w.colour))
        ) as cuvee_colours,
        bool_or(w.role = 'sparkling') as is_sparkling
    from placed as p
    inner join (
        select role, colour, ' ' || word || ' ' as word
        from {{ staged('ontology_label_words') }}
        where role in ('colour', 'sparkling')
    ) as w on contains(p.label || p.cuvee, w.word)
    group by p.wine_id
),

-- An appellation whose every style is that of a sparkling wine makes no other.
sparkling_places as (
    select scope_id as appellation_id
    from {{ staged('ontology_styles') }}
    where scope = 'appellation'
    group by scope_id
    having bool_and(is_sparkling)
),

grape_colours as (
    select p.wine_id, any_value(g.colour) as colour
    from placed as p, unnest(p.stated_grapes) as s (grape_id)
    inner join {{ staged('ontology_grapes') }} as g on g.grape_id = s.grape_id
    group by p.wine_id
    having count(distinct g.colour) = 1
),

evidence as (
    select
        p.*,
        coalesce(t.cuvee_colours, []) as cuvee_colours,
        coalesce(
            {{ colour_in_title("p.title", "''") }},
            case when len(t.label_colours) = 1 then t.label_colours[1] end,
            -- Without its accent, rosé can be a flower.
            case when len(t.cuvee_colours) = 1 then nullif(t.cuvee_colours[1], 'rose') end
        ) as label_colour,
        -- Not of grapes of the other colour: then the place or the grapes are not right, and neither tells.
        case
            when len(p.node_colours) = 1 and (g.colour is null or g.colour = p.node_colours[1] or p.node_colours[1] = 'rose')
                then p.node_colours[1]
        end as only_colour,
        -- Not against a word in the cuvée that may mean another colour.
        case
            when
                coalesce(t.cuvee_colours, []) = [] and (p.node_colours = [] or list_contains(p.node_colours, g.colour))
                and not (g.colour = 'red' and r.appellation_id is not null)
                then g.colour
        end as grape_colour,
        coalesce(p.stated_sparkling, case when t.is_sparkling or s.appellation_id is not null then true end)
            as told_sparkling,
        -- Not against the grapes that somebody stated. Red ones make a rosé too, and a white wine that sparkles; white ones an
        -- orange wine.
        case
            when
                p.has_grapes_of_a_page or g.colour is null or p.colour_on_a_page = g.colour
                or (g.colour = 'red' and (p.colour_on_a_page = 'rose' or (p.colour_on_a_page = 'white' and told_sparkling)))
                or (g.colour = 'white' and p.colour_on_a_page = 'orange')
                then p.colour_on_a_page
        end as page_colour
    from placed as p
    left join told as t on t.wine_id = p.wine_id
    left join sparkling_places as s on s.appellation_id = p.appellation_id
    left join grape_colours as g on g.wine_id = p.wine_id
    left join {{ staged('ontology_rose_places') }} as r on r.appellation_id = p.appellation_id
),

-- Not of a wine with grapes on record, a colour word in its cuvée, or bubbles: then more is known than a share can weigh.
likely as (
    select e.wine_id, l.colour, l.basis
    from evidence as e
    inner join {{ ref('int_likely_colours') }} as l on l.wine_id = e.wine_id
    where e.stated_grapes = [] and e.unknown_grapes = [] and e.cuvee_colours = [] and e.told_sparkling is not true
),

typed as (
    select
        e.*,
        coalesce(stated_colour, label_colour, only_colour, page_colour, grape_colour, k.colour) as colour,
        case
            when stated_colour is not null then 'stated'
            when label_colour is not null then 'label'
            when only_colour is not null then 'appellation'
            when page_colour is not null then 'page'
            when grape_colour is not null then 'grape'
            when k.colour is not null then 'likely_' || k.basis
            else 'unknown'
        end as colour_basis,
        coalesce(told_sparkling, false) as is_sparkling
    from evidence as e
    left join likely as k on k.wine_id = e.wine_id
),

-- The kind of blend the label names, such as a Meritage: at the end of a name, where it says what the wine is, not in
-- "Claret Vineyard", nor beside the name of a grape. Of several, one that is made in the colour of the wine.
label_blends as (
    select t.wine_id, arg_min(b.grape_id, (s.scope_id is null, b.grape_id)) as grape_id
    from typed as t
    inner join {{ ref('int_wine_facts') }} as c on c.wine_id = t.wine_id
    cross join unnest([c.cuvee, c.classification]) as own (name)
    inner join {{ staged('ontology_label_blends') }} as b
        on contains(' ' || {{ normalise("own.name") }} || ' ', ' ' || b.name_norm || ' ')
    cross join (
        select list(word) as words from {{ staged('ontology_label_words') }} where role = 'after_a_blend'
    ) as may_follow
    left join {{ staged('ontology_styles') }} as s
        on s.scope = 'grape' and s.scope_id = b.grape_id and s.colour = t.colour
    where
        t.stated_grapes = []
        and list_has_all(
            list_append(may_follow.words, ''),
            string_split(trim(split_part(' ' || {{ normalise("own.name") }} || ' ', ' ' || b.name_norm || ' ', 2)), ' ')
        )
        and not exists (
            select *
            from {{ staged('ontology_grape_names') }} as n
            inner join {{ staged('ontology_grapes') }} as g on g.grape_id = n.grape_id
            where not g.is_blend and contains(t.cuvee, ' ' || n.name_norm || ' ')
        )
    group by t.wine_id
),

-- The usual grapes cover every colour of the appellation: a still white or red keeps those of its own.
own_colour as (
    select t.wine_id, list(a.grape_id order by a.place) as grape_ids
    from typed as t, unnest(t.node_grapes) with ordinality as a (grape_id, place)
    inner join {{ staged('ontology_grapes') }} as g on g.grape_id = a.grape_id
    where not t.is_sparkling and t.colour <> 'rose' and g.colour = case t.colour when 'orange' then 'white' else t.colour end
    group by t.wine_id
)

select
    t.wine_id,
    t.appellation_id,
    t.colour,
    t.colour_basis,
    t.is_sparkling,
    t.told_sparkling,
    t.stated_grapes as grapes,
    case when t.stated_grapes <> [] then [] else coalesce(o.grape_ids, t.node_grapes) end as usual_grapes,
    case when t.stated_grapes <> [] then 'stated' when t.node_grapes <> [] then 'appellation' else 'unknown' end
        as grapes_basis,
    t.unknown_grapes,
    b.grape_id as label_blend,
    t.soils
from typed as t
left join own_colour as o on o.wine_id = t.wine_id
left join label_blends as b on b.wine_id = t.wine_id
