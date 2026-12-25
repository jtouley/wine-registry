-- What is on record about each wine before anything is worked out: what the owner, a label or an order states (int_wine_claims),
-- and from the pages the assistant read what none of them states. A page never replaces a statement of theirs, only one of
-- reference data. facts_from_the_web says what is from which page.
{% set plain = ["producer", "appellation_label", "colour", "abv"] %}
with agreed as (
    select
        wine_id,
        {% for fact in plain + ["grapes", "grape_shares"] %}
        arg_max({'said': said, 'page': page}, recorded_at) filter (where fact = '{{ fact }}') as {{ fact }},
        {% endfor %}
        arg_max(names, recorded_at) filter (where fact = 'grapes') as names,
        arg_max(shares, recorded_at) filter (where fact = 'grape_shares') as shares
    from {{ ref('int_page_facts') }}
    where not is_disputed
    group by wine_id
),

taken as (
    select
        c.wine_id,
        {% for fact in plain %}
        case when c.{{ fact }} is null or list_contains(c.only_in_reference_data, '{{ fact }}') then p.{{ fact }} end as {{ fact }},
        {% endfor %}
        case when c.grapes is null then p.grapes end as grapes,
        coalesce(c.grapes, p.names) as names,
        case when c.grape_shares is null then p.grape_shares end as grape_shares,
        p.shares
    from {{ ref('int_wine_claims') }} as c
    inner join agreed as p on p.wine_id = c.wine_id
),

-- The shares go to the grapes on record, and only when the page names every one of them: it adds no grape to what the owner or
-- the label says.
shared as (
    select wine_id, list_transform(keys, lambda grape: map_extract_value(shares, grape)) as shares
    from (
        select t.wine_id, any_value(t.shares) as shares, list(coalesce(g.grape_id, {{ normalise("t.name") }}) order by t.place) as keys
        from (
            select wine_id, shares, unnest(names) as name, generate_subscripts(names, 1) as place
            from taken
            where grape_shares is not null
        ) as t
        left join {{ staged('ontology_grape_names') }} as g on g.name_norm = {{ normalise("t.name") }}
        group by t.wine_id
    )
    where len(keys) = len(list_distinct(keys)) and list_has_all(map_keys(shares), keys)
)

select
    c.* exclude (only_in_reference_data) replace (
        coalesce(t.producer.said, c.producer) as producer,
        coalesce(t.appellation_label.said, c.appellation_label) as appellation_label,
        coalesce(try_cast(t.abv.said as double), c.abv) as abv,
        -- The words of a label tell the colour too, and go before a page: int_wine_traits decides.
        case when t.colour is null then c.colour end as colour,
        coalesce(t.names, c.grapes) as grapes,
        coalesce(s.shares, c.grape_shares) as grape_shares
    ),
    t.colour.said as colour_on_a_page,
    list_filter([
        {% for fact in plain + ["grapes"] %}
        '{{ fact }}: ' || t.{{ fact }}.said || ' (' || t.{{ fact }}.page || ')',
        {% endfor %}
        case when s.wine_id is not null then 'grape_shares: ' || t.grape_shares.said || ' (' || t.grape_shares.page || ')' end
    ], lambda fact: fact is not null) as facts_from_the_web
from {{ ref('int_wine_claims') }} as c
left join taken as t on t.wine_id = c.wine_id
left join shared as s on s.wine_id = c.wine_id
