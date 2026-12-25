-- What is on record about each wine before anything is worked out: what the owner, a label or an order states (int_wine_claims),
-- and from the pages the assistant read what none of them states. A page never replaces a statement of theirs, only one of
-- reference data, and gives no shares that contradict one: contradicted_by_page has them, for mart_review_queue.
-- One completes a cuvée that the label showed in part. facts_from_the_web says what is from which page.
{% set plain = ["producer", "appellation_label", "colour", "abv"] %}
with agreed as (
    select
        wine_id,
        {% for fact in plain + ["cuvee", "grapes", "grape_shares"] %}
        arg_max({'said': said, 'page': page}, recorded_at) filter (where fact = '{{ fact }}') as {{ fact }},
        {% endfor %}
        arg_max(names, recorded_at) filter (where fact = 'grapes') as names,
        arg_max(shares, recorded_at) filter (where fact = 'grape_shares') as shares
    from {{ ref('int_page_facts') }}
    where not is_disputed
    group by wine_id
),

wanted as (
    select
        c.wine_id,
        {% for fact in plain %}
        case when c.{{ fact }} is null or list_contains(c.only_in_reference_data, '{{ fact }}') then p.{{ fact }} end as {{ fact }},
        {% endfor %}
        p.cuvee,
        case when c.grapes is null then p.grapes end as grapes,
        coalesce(c.grapes, p.names) as names,
        case when c.grape_shares is null then p.grape_shares end as grape_shares,
        p.shares
    from {{ ref('int_wine_claims') }} as c
    inner join agreed as p on p.wine_id = c.wine_id
),

-- Shares belong to the grapes of their page. They go to those of another page only when it names the same ones, and to those on
-- record when it names every one of them and the largest is among them: they add no grape to what the owner or the label says.
shared as (
    select
        wine_id,
        list_transform(keys, lambda grape: map_extract_value(shares, grape)) as shares,
        len(keys) = len(list_distinct(keys)) and list_has_all(map_keys(shares), keys) as has_each,
        if(
            is_a_pages,
            list_has_all(keys, map_keys(shares)),
            list_has_any(keys, list_filter(map_keys(shares), lambda k: map_extract_value(shares, k) = list_max(map_values(shares))))
        ) as is_this_blend,
        has_each and not is_a_pages and not is_this_blend as is_another
    from (
        select
            t.wine_id, any_value(t.shares) as shares, bool_or(t.is_a_pages) as is_a_pages,
            list(coalesce(g.grape_id, {{ normalise("t.name") }}) order by t.place) as keys
        from (
            select wine_id, shares, grapes is not null as is_a_pages, unnest(names) as name, generate_subscripts(names, 1) as place
            from wanted
            where grape_shares is not null
        ) as t
        left join {{ staged('ontology_grape_names') }} as g on g.name_norm = {{ normalise("t.name") }}
        group by t.wine_id
    )
),

taken as (
    select
        w.* exclude (shares) replace (case when s.has_each and s.is_this_blend then w.grape_shares end as grape_shares),
        case when s.has_each and s.is_this_blend then s.shares end as shares,
        case
            when s.is_another
                then {
                    'page': w.grape_shares.page,
                    'otherwise': 'the grapes ' || w.grape_shares.said || ', on record ' || array_to_string(w.names, ', ')
                }
        end as contradicted_by_page
    from wanted as w
    left join shared as s on s.wine_id = w.wine_id
)

select
    c.* exclude (only_in_reference_data, cuvee_photo) replace (
        coalesce(t.cuvee.said, c.cuvee) as cuvee,
        coalesce(t.producer.said, c.producer) as producer,
        coalesce(t.appellation_label.said, c.appellation_label) as appellation_label,
        coalesce(try_cast(t.abv.said as double), c.abv) as abv,
        -- The words of a label tell the colour too, and go before a page: int_wine_traits decides.
        case when t.colour is null then c.colour end as colour,
        coalesce(t.names, c.grapes) as grapes,
        coalesce(t.shares, c.grape_shares) as grape_shares
    ),
    t.colour.said as colour_on_a_page,
    t.grapes is not null as has_grapes_of_a_page,
    t.contradicted_by_page,
    list_filter([
        {% for fact in plain + ["cuvee", "grapes", "grape_shares"] %}
        '{{ fact }}: ' || t.{{ fact }}.said || ' (' || t.{{ fact }}.page || ')'{{ "," if not loop.last }}
        {% endfor %}
    ], lambda fact: fact is not null) as facts_from_the_web
from {{ ref('int_wine_claims') }} as c
left join taken as t on t.wine_id = c.wine_id
