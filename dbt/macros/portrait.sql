{#- What stored reviews say of each wine of `subjects`, put together: mart_wine_summaries asks it of the cellar's wines,
    wine_registry.portrait of a wine that look_up_wine found. So it takes relations by name and needs no var.

    reviews: the shape of mart_review_words. subjects: subject_id, maker_key, core, place_words, place_key, at_country,
    colour, grapes (stated), kind_grape, vintage, at_place (the appellation: what maker and kind go by). name is what the wine is called; core the same with its place; place_words the place. extra: further evidence as subject_id, level, source_id, vintage, codes.
    rules: `portrait` of config/search.yaml. only_evidence gives the reviews of every level instead, to measure them.

    A level is used alone, the closest that has enough: levels are never mixed. -#}
{% macro portrait(reviews, subjects, rules, extra=none, only_evidence=false) -%}
    {%- set levels = ["year", "wine", "maker", "kind"] %}
    with house as (
        select s.subject_id, s.vintage as wanted_year, s.colour as wanted_colour, s.grapes, s.kind_grape,
            s.name as asked_name, s.core as wanted_core,
            len(list_filter(s.name, lambda w: not list_contains(s.place_words, w))) > 0 as is_named,
            r.*,
            s.at_place is null or r.place_key = s.at_place or starts_with(r.place_key, s.at_place || ' → ') as within
        from {{ subjects }} as s
        inner join {{ reviews }} as r on r.maker_key = s.maker_key
        where within or r.place_key is null or starts_with(s.place_key, r.place_key || ' → ')
    ),

    -- A maker may sell one name in two colours: only the wine's own, and none when that is not known and they differ.
    coloured as (
        select * from house
        qualify case
            when wanted_colour is not null then colour = wanted_colour
            else colour is not null
                and min(coalesce(colour, '?')) over (partition by subject_id)
                    = max(coalesce(colour, '?')) over (partition by subject_id)
        end
    ),

    named as (
        select *,
            list_filter(core, lambda w: not list_contains(place_words, w)) as own_name,
            min(coalesce(grape_id, '?')) over (partition by subject_id)
                = max(coalesce(grape_id, '?')) over (partition by subject_id) as one_grape
        from coloured
    ),

    -- A name of maker and place alone is the wine only with its one stated grape, or when all the maker's wines there agree:
    -- the wine that is named after a place may be of another grape.
    matched as (
        select *,
            coalesce(
                (wanted_core = core or (len(asked_name) > 0 and asked_name = own_name)) and case
                    when is_named then len(grapes) = 0 or grape_id is null or list_contains(grapes, grape_id)
                    when len(grapes) > 0 then len(grapes) = 1 and grape_id = grapes[1]
                    else one_grape and grape_id is not null
                end, false
            ) as is_same
        from named
    ),

    evidence as (
        select subject_id, case when vintage = wanted_year then 'year' else 'wine' end as level,
            reference_id as source_id, vintage, codes, false as is_page
        from matched
        where is_same and has_text

        union all

        select subject_id, 'maker', reference_id, vintage, codes, false
        from matched
        where not is_same and has_text and within and (kind_grape is null or grape_id = kind_grape)

        union all

        select s.subject_id, 'kind', r.reference_id, r.vintage, r.codes, false
        from {{ subjects }} as s
        inner join {{ reviews }} as r on r.grape_id = s.kind_grape and r.colour = s.colour
        where r.has_text and not s.at_country
            and (r.place_key = s.at_place or starts_with(r.place_key, s.at_place || ' → '))
        {%- if extra %}

        union all

        select subject_id, level, source_id, vintage, codes, true from {{ extra }}
        {%- endif %}
    ),

    {%- if only_evidence %}
    unused as (select 1)
    select * from evidence
    {%- else %}

    {{ apart(reviews, subjects, rules) }},

    counted as (
        select subject_id, level,
            count(distinct source_id) filter (where not is_page)::integer as reviews,
            count(distinct source_id) filter (where is_page)::integer as pages,
            min(vintage)::integer as year_from,
            max(vintage)::integer as year_to
        from evidence
        group by subject_id, level
    ),

    chosen as (
        select * from counted
        where case level
            {%- for level in levels if level in rules.enough %}
            when '{{ level }}' then reviews + pages >= {{ rules.enough[level] }}
            {%- endfor %}
            else false
        end
        qualify row_number() over (
            partition by subject_id order by list_position({{ levels }}, level)
        ) = 1
    ),

    said as (
        select subject_id, code, count(distinct source_id)::integer as times
        from (select subject_id, level, source_id, unnest(codes) as code from evidence)
        inner join chosen using (subject_id, level)
        group by subject_id, code
    ),

    heard as (
        select subject_id,
            list(code || ' ' || times order by times desc, code) as said
        from said
        inner join chosen using (subject_id)
        -- Nobody asks a white for its tannin: words like "structured" are not meant so there.
        where times >= greatest(least({{ rules.said_by }}, reviews + pages), {{ rules.said_share }} * (reviews + pages))
            and not (code in ('tannin+', 'tannin-') and subject_id in (
                select subject_id from {{ subjects }} where colour in ('white', 'rose')
            ))
        group by subject_id
    ),

    disagreeing as (
        select subject_id, list(axis order by axis) as disagrees
        from (
            select subject_id, code[:-2] as axis, min(times) as fewer, sum(times) as spoke
            from said
            where right(code, 1) in ('+', '-')
            group by subject_id, axis
            having count(*) = 2
        )
        where fewer >= 2 and fewer >= {{ rules.disagree }} * spoke
        group by subject_id
    )

    select s.subject_id, c.level, coalesce(c.reviews, 0) as reviews, coalesce(c.pages, 0) as pages, c.year_from,
        c.year_to, coalesce(h.said, []) as said, coalesce(d.disagrees, []) as disagrees, a.level as apart_level,
        a.reviews as apart_reviews, a.year_from as apart_year_from, a.year_to as apart_year_to,
        coalesce(a.sets_apart, []) as sets_apart
    from {{ subjects }} as s
    left join chosen as c using (subject_id)
    left join heard as h using (subject_id)
    left join disagreeing as d using (subject_id)
    left join set_apart as a using (subject_id)
    {%- endif %}
{%- endmacro %}

{#- The CTE `set_apart` of the macro above: what sets a wine apart from its kind, by the closest of `wine` and `maker`
    that has enough, with how many reviews and of which years. Measured by scripts/measure_portrait.py --apart. -#}
{% macro apart(reviews, subjects, rules) -%}
    {%- set rule = rules.apart %}
    other_years as (
        select subject_id, level, count(distinct source_id)::integer as reviews, min(vintage)::integer as year_from,
            max(vintage)::integer as year_to
        from evidence
        where level in ('wine', 'maker') and not is_page
        group by subject_id, level
        having count(distinct source_id) >= {{ rule.at_least }}
    ),

    -- The maker's other wines speak only where nothing is stored of the wine itself.
    nearest as (
        select * from other_years
        where level = 'wine'
            or subject_id not in (select subject_id from evidence where level in ('year', 'wine'))
    ),

    -- The kind is without the maker, as it was measured.
    sides as (
        select e.subject_id, e.level = 'kind' as is_kind, r.codes
        from evidence as e
        inner join {{ reviews }} as r on r.reference_id = e.source_id
        inner join {{ subjects }} as s on s.subject_id = e.subject_id
        left join nearest as n on n.subject_id = e.subject_id and n.level = e.level
        where n.level is not null or (e.level = 'kind' and r.maker_key <> s.maker_key)
    ),

    sizes as (
        select subject_id, count(*) filter (where is_kind) as of_kind, count(*) filter (where not is_kind) as of_wine
        from sides
        group by subject_id
        having of_kind >= {{ rules.enough["kind"] }} and of_wine > 0
    ),

    words as (
        select subject_id, code, count(*) filter (where is_kind) as of_kind, count(*) filter (where not is_kind) as of_wine
        from (select subject_id, is_kind, unnest(codes) as code from sides)
        where contains(code, ':')
        group by subject_id, code
    ),

    set_apart as (
        select n.subject_id, n.level, n.reviews, n.year_from, n.year_to,
            list(w.code order by w.of_wine desc, w.code) as sets_apart
        from nearest as n
        inner join sizes as z using (subject_id)
        inner join words as w using (subject_id)
        where w.of_wine >= {{ rule.at_least }}
            and (w.of_wine + {{ rule.prior }} * w.of_kind / z.of_kind) / (z.of_wine + {{ rule.prior }})
                >= greatest({{ rule.times }} * w.of_kind / z.of_kind, w.of_kind / z.of_kind + {{ rule.above }})
        group by n.subject_id, n.level, n.reviews, n.year_from, n.year_to
    )
{%- endmacro %}

{#- What a wine is called, with its place: without the maker's words, the grape's and those that tell no two wines apart.
    One wine of two sources has the same. -#}
{% macro designation(words, others) -%}
    list_sort(list_distinct(list_filter({{ words }}, lambda w: not list_contains({{ others }}, w)
        and not list_contains({{ var("same_wine_without") + var("portrait")["same_house"] }}, w))))
{%- endmacro %}
