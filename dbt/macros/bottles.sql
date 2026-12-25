{# Whether a status is that of a bottle that never was in the cellar, though it was ordered: NEVER_HERE in ingest/change.py. #}
{% macro never_here(status) %}{{ status }} in ('on_order', 'cancelled', 'arrived_broken'){% endmacro %}

{# What became of an order, in words, from the event that says so. #}
{% macro order_came_to(event_type) -%}
    case {{ event_type }} when 'acquired' then 'arrived' when 'arrived_broken' then 'came broken' else 'was cancelled' end
{%- endmacro %}

{#- Whether what was first written at `noted_at` was said of a faulty bottle, a row of int_faulty_bottles, and not of a good one that
    had been open since an earlier day. -#}
{% macro said_of_the_fault(noted_at, faulty) -%}
    ({{ noted_at }} >= {{ faulty }}.noted_at or coalesce({{ faulty }}.opened_on, {{ local(noted_at) }}::date) >= {{ faulty }}.found_on)
{%- endmacro %}
