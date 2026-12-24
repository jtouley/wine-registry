{#- A file written by the stage step (warehouse.stage_all). -#}
{% macro staged(name) -%}
    read_parquet('{{ var("staged") }}/{{ name }}.parquet')
{%- endmacro %}
