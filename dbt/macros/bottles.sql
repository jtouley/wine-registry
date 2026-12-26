{# What became of an order, in words, from the event that says so. #}
{% macro order_came_to(event_type) -%}
    case {{ event_type }} when 'acquired' then 'arrived' when 'arrived_broken' then 'came broken' else 'was cancelled' end
{%- endmacro %}

{#- Whether what was first written at `noted_at` was said of a faulty bottle, a row of int_faulty_bottles, and not of a good one that
    had been open since an earlier day. -#}
{% macro said_of_the_fault(noted_at, faulty) -%}
    ({{ noted_at }} >= {{ faulty }}.noted_at or coalesce({{ faulty }}.opened_on, cast({{ local(noted_at) }} as date)) >= {{ faulty }}.found_on)
{%- endmacro %}

{#- Whether a line of the lake still counts. One that says nothing of it was never taken back. -#}
{% macro stands(line) -%}
    {{ line }}.taken_back is not true
{%- endmacro %}
