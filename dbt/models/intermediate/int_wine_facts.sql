-- What is on record about each wine before anything is worked out: what the owner, a label or an order states (int_wine_claims),
-- and from the pages the assistant read what none of them states (int_wine_page_facts). A page never replaces a statement of
-- theirs, only one of reference data, and gives no shares that contradict one: contradicted_by_page has them, for
-- mart_review_queue. facts_from_the_web says what is from which page.
{% set stated = [
    "cuvee", "classification", "region_label", "country_label", "importer", "barcode", "window_override_reason", "sweetness",
    "is_sparkling", "oak_regime", "soil", "acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness",
    "aromatic_spice", "serve_temp_min_c", "serve_temp_max_c", "decant_minutes", "vintage_status", "vintage",
    "stated_peak_start", "stated_peak_end", "peak_start", "peak_end",
] %}
select
    c.wine_id,
    {% for field in stated %}
    c.{{ field }},
    {% endfor %}
    coalesce(p.producer, c.producer) as producer,
    coalesce(p.appellation_label, c.appellation_label) as appellation_label,
    coalesce(p.abv_percent, c.abv) as abv,
    -- The words of a label tell the colour too, and go before a page: int_wine_traits decides.
    case when p.colour is null then c.colour end as colour,
    p.colour as colour_on_a_page,
    coalesce(p.grape_names, c.grapes) as grapes,
    p.grape_names is not null as has_grapes_of_a_page,
    case when s.are_taken then s.shares else c.grape_shares end as grape_shares,
    case
        when s.are_anothers
            then {
                    'page': p.page_of_grape_shares,
                    'otherwise': 'the grapes ' || p.grape_shares || ', on record ' || array_to_string(c.grapes, ', ')
                }
    end as contradicted_by_page,
    list_filter([
        {% for fact in ["producer", "appellation_label", "colour", "abv", "grapes"] %}
        '{{ fact }}: ' || p.{{ fact }} || ' (' || p.page_of_{{ fact }} || ')',
        {% endfor %}
        case when s.are_taken then 'grape_shares: ' || p.grape_shares || ' (' || p.page_of_grape_shares || ')' end
    ], lambda fact: fact is not null) as facts_from_the_web
from {{ ref('int_wine_claims') }} as c
left join {{ ref('int_wine_page_facts') }} as p on c.wine_id = p.wine_id
left join {{ ref('int_wine_page_shares') }} as s on c.wine_id = s.wine_id
