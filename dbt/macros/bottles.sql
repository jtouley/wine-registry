{#- Whether what was first written at `noted_at` was said of a faulty bottle, with the times of int_faulty_bottles, and not of a
    good one that had been open since an earlier day. -#}
{% macro said_of_the_fault(noted_at, fault_noted_at, opened_on, found_on) -%}
    ({{ noted_at }} >= {{ fault_noted_at }} or coalesce({{ opened_on }}, cast({{ local(noted_at) }} as date)) >= {{ found_on }})
{%- endmacro %}
