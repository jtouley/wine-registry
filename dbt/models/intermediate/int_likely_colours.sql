-- The colour a wine most likely is, by the outside wines: for int_wine_traits, which takes it only where nothing tells the
-- colour. First the same maker's wines of that name and place, when all of them have one colour, else all wines of the
-- place, when two thirds of them have one (likely_colour in config/recommendations.yaml). Never stated by anyone. A "same
-- wine" needs a word of its own beyond the maker and the place: else the maker's other wine of the place would answer.
with recursive appellations as (
    select appellation_id, appellation_id as base_id, level, parent_id from {{ ref('ontology_appellations') }}
    union all
    -- A climat or cru counts as its appellation.
    select a.appellation_id, p.appellation_id, p.level, p.parent_id
    from appellations as a
    inner join {{ ref('ontology_appellations') }} as p on p.appellation_id = a.parent_id
    where a.level in ('climat', 'cru_tier')
),

base as (
    select appellation_id, base_id from appellations where level not in ('climat', 'cru_tier')
),

-- Words that say where a wine is from, which make no name: those of its place and of the one above it, and "cru".
placed as (
    select b.appellation_id, list_distinct(flatten(list(string_split(n.name_norm, ' ')))) as words
    from base as b
    inner join {{ ref('ontology_names') }} as n on n.appellation_id in (b.appellation_id, b.base_id)
    group by b.appellation_id
),

wines as (
    select
        c.wine_id,
        b.base_id,
        coalesce(n.colours, []) as covers,
        {{ maker_words("c.producer") }} as maker,
        list_filter(
            {{ maker_words("c.cuvee") }},
            lambda w: not list_contains(maker, w) and not list_contains(p.words, w) and w not in ('1er', 'grand', 'cru')
        ) as name
    from {{ ref('int_wine_facts') }} as c
    inner join {{ ref('int_wine_appellations') }} as r on r.wine_id = c.wine_id
    inner join base as b on b.appellation_id = r.appellation_id
    inner join {{ ref('ontology_appellations') }} as n on n.appellation_id = r.appellation_id
    left join placed as p on p.appellation_id = r.appellation_id
    -- A grape in the name tells its own colour, or none: nothing is guessed against it.
    where
        not exists (
            select 1 from {{ ref('ontology_grape_names') }} as g
            where contains(' ' || {{ normalise("concat_ws(' ', c.cuvee, c.appellation_label)") }} || ' ', ' ' || g.name_norm || ' ')
        )
),

labels as (
    select appellation_label, {{ normalise("appellation_label") }} as name_norm
    from (select distinct appellation_label from {{ ref('dim_reference_wines') }} where appellation_label is not null)
),

places as (
    select l.appellation_label, b.base_id
    from labels as l
    inner join {{ ref('ontology_names') }} as n on n.name_norm = l.name_norm
    inner join base as b on b.appellation_id = n.appellation_id
    qualify row_number() over (partition by l.appellation_label order by n.depth desc, b.base_id) = 1
),

outside as (
    select p.base_id, r.producer, r.title, r.colour
    from {{ ref('dim_reference_wines') }} as r
    inner join places as p on p.appellation_label = r.appellation_label
    where r.colour is not null and p.base_id in (select base_id from wines)
),

makers as (
    select producer, {{ maker_words("producer") }} as maker
    from (select distinct producer from outside where producer is not null)
),

same_wine as (
    select w.wine_id, o.colour, count(*) as wines
    from wines as w
    inner join makers as m on list_sort(m.maker) = list_sort(w.maker)
    inner join outside as o on o.producer = m.producer and o.base_id = w.base_id
    where w.maker <> [] and w.name <> [] and list_has_all(string_split({{ normalise("o.title") }}, ' '), w.name)
    group by all
),

same_place as (
    select w.wine_id, o.colour, count(*) as wines
    from wines as w
    inner join (select base_id, colour from outside) as o on o.base_id = w.base_id
    group by all
),

shares as (
    select 'wine' as basis, 1 as preference, wine_id, colour, wines, wines / sum(wines) over (partition by wine_id) as share,
        sum(wines) over (partition by wine_id) as of_all
    from same_wine
    union all
    select 'place', 2, wine_id, colour, wines, wines / sum(wines) over (partition by wine_id),
        sum(wines) over (partition by wine_id)
    from same_place
)

select s.wine_id, s.colour, s.basis, s.share, s.of_all as outside_wines
from shares as s
inner join wines as w on w.wine_id = s.wine_id
where
    case
        when s.basis = 'wine' then s.share = 1
        else
            s.share >= {{ var("recommendations")["likely_colour"]["share"] }}
            and s.of_all >= {{ var("recommendations")["likely_colour"]["min_wines"] }}
    end
    and (w.covers = [] or list_contains(w.covers, s.colour))
    -- Where the maker sells that very name in two colours, nothing is better than a guess.
    and s.wine_id not in (select wine_id from shares where basis = 'wine' and share < 1)
-- Of a share above a half there is one colour.
qualify row_number() over (partition by s.wine_id order by s.preference) = 1
