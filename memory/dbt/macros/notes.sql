{#- How a day, a quotation and a list stand in a note (mart_memory_notes). -#}
{% macro day_of(date) -%}
    strftime({{ date }}, '%-d %b %Y')
{%- endmacro %}

{% macro shortened(text, length) -%}
    case when len({{ text }}) > {{ length }} then rtrim(left({{ text }}, {{ length - 1 }})) || '…' else {{ text }} end
{%- endmacro %}

{#- A text with a full stop, unless it ends in a mark of its own. -#}
{% macro sentence(text) -%}
    regexp_replace({{ text }}, '([^.!?…”")][”")]*)$', '\1.')
{%- endmacro %}

{#- A text of somebody's, in quotation marks that nothing in it can close. -#}
{% macro in_quotes(text, length) -%}
    '“' || translate({{ shortened(clean(text), length) }}, '“”', '‘’') || '”'
{%- endmacro %}

{#- Words as they were said, with a full stop behind when they have none. -#}
{% macro quotation(text, length=600) -%}
    {{ sentence(in_quotes(text, length)) }}
{%- endmacro %}

{#- "one, two and three"; null for an empty list. -#}
{% macro listed(names) -%}
    case
        when len({{ names }}) < 2 then {{ names }}[1]
        else array_to_string({{ names }}[:-2], ', ') || ' and ' || {{ names }}[-1]
    end
{%- endmacro %}

{#- The first words of a text as part of a note's name; empty when it has no Latin letter or digit. -#}
{% macro slug(text) -%}
    array_to_string(
        list_filter(regexp_extract_all(strip_accents(lower({{ text }})), '[a-z0-9]+'), lambda word: len(word) < 16)[:4], '-'
    )
{%- endmacro %}
