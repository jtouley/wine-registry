-- What a web page adds to each wine that has a page, one row per wine: of the facts that nobody else states, or only reference
-- data, the ones that the pages agree on, each from the page that was read last.
{% set facts = ["producer", "appellation_label", "colour", "abv", "grapes", "grape_shares"] %}
with newest as (
    select p.*
    from {{ ref('int_page_facts') }} as p
    inner join {{ ref('int_wine_claims') }} as c on p.wine_id = c.wine_id
    where
        not p.is_disputed
        and (
            list_contains(c.only_in_reference_data, p.fact)
            {% for fact in facts %}
            or (p.fact = '{{ fact }}' and c.{{ fact }} is null)
            {% endfor %}
        )
    qualify row_number() over (partition by p.wine_id, p.fact order by p.recorded_at desc, p.finding_id desc) = 1
)

select
    wine_id,
    {% for fact in facts %}
    min(said) filter (where fact = '{{ fact }}') as {{ fact }},
    min(page) filter (where fact = '{{ fact }}') as page_of_{{ fact }},
    {% endfor %}
    min(abv) filter (where fact = 'abv') as abv_percent,
    min(names) filter (where fact = 'grapes') as grape_names,
    min(shares) filter (where fact = 'grape_shares') as shares
from newest
group by wine_id
