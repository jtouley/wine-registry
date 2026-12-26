{#- What stored reviews say of each wine of `subjects`, put together: mart_wine_summaries asks it of the cellar's wines,
    wine_registry.portrait of a wine that look_up_wine found. So it takes relations by name and needs no var.

    reviews: the shape of mart_review_words. subjects: subject_id, maker_key, core, place_words, place_key, at_country,
    colour, grapes (stated), kind_grape, vintage, house_name, house_kind, at_place (the appellation: what maker and kind go by). name is what the wine is called; core the same with its place; place_words the place. extra: further evidence as subject_id, level, source_id, vintage, codes.
    rules: `portrait` of config/search.yaml. only_evidence gives the reviews of every level instead, to measure them.

    A level is used alone, the closest that has enough: levels are never mixed. -#}
{% macro portrait(reviews, subjects, rules, extra=none, only_evidence=false) -%}
    {%- set levels = ["year", "wine", "maker", "kind"] %}
    with house as (
        select s.subject_id, s.vintage as wanted_year, s.colour as wanted_colour, s.grapes, s.kind_grape,
            s.name as asked_name, s.core as wanted_core,
            coalesce(r.house_name = s.house_name and r.house_kind = s.house_kind, false) as is_spelled,
            -- Another spelling of the house: one only leaves out what the other says ("Chateau X", "X").
            coalesce(r.house_name = s.house_name and (list_has_all(r.house_kind, s.house_kind)
                or list_has_all(s.house_kind, r.house_kind)), false) as may_be_house,
            len(list_filter(s.name, lambda w: not list_contains(s.place_words, w))) > 0 as is_named,
            r.*,
            s.at_place is null or r.place_key = s.at_place or starts_with(r.place_key, s.at_place || ' → ') as within
        from {{ subjects }} as s
        inner join {{ reviews }} as r on r.maker_key = s.maker_key
        where within or r.place_key is null or starts_with(s.place_key, r.place_key || ' → ')
    ),

    -- Houses of one name are not one house: the wine's own spelling first, else the one other that may be it.
    housed as (
        select * from house
        where may_be_house
        qualify case
            when bool_or(is_spelled) over (partition by subject_id) then is_spelled
            else min(array_to_string(house_kind, ' ')) over (partition by subject_id)
                = max(array_to_string(house_kind, ' ')) over (partition by subject_id)
        end
    ),

    -- A maker may sell one name in two colours: only the wine's own, and none when that is not known and they differ.
    coloured as (
        select * from housed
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
                (wanted_core = core or (len(asked_name) > 0 and asked_name = own_name))
                -- A premier or grand cru is not the wine of the village, whichever of the two says so.
                and {{ cru_of("wanted_core") }} = {{ cru_of("core") }}
                and case
                    when is_named then len(grapes) = 0 or grape_id is null or list_contains(grapes, grape_id)
                    when len(grapes) > 0 then len(grapes) = 1 and grape_id = grapes[1]
                    else one_grape and grape_id is not null
                end, false
            ) as is_same
        from named
    ),

    evidence as (
        -- Without a year, the reviews that name none are this very wine's.
        select subject_id, case when vintage is not distinct from wanted_year then 'year' else 'wine' end as level,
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
        where r.has_text and not s.at_country and r.maker_key is distinct from s.maker_key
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
            count(distinct source_id) filter (where is_page and vintage is null)::integer as pages_without_year,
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

    -- How often each code is said, with how many say either side of its axis. Nobody asks a white for its tannin:
    -- words like "structured" are not meant so there.
    said as (
        select e.subject_id, e.code, count(distinct e.source_id)::integer as times, any_value(c.reviews + c.pages) as n,
            right(e.code, 1) in ('+', '-') as is_axis,
            case when is_axis then e.code[:-2] else e.code end as axis
        from (select subject_id, level, source_id, unnest(codes) as code from evidence) as e
        inner join chosen as c using (subject_id, level)
        inner join {{ subjects }} as s using (subject_id)
        where not (e.code in ('tannin+', 'tannin-') and coalesce(s.colour, '') in ('white', 'rose'))
        group by e.subject_id, e.code
    ),

    spoken as (
        select *, sum(times) over sides as spoke, min(times) over sides as fewer, count(*) over sides as ways
        from said
        window sides as (partition by subject_id, axis)
    ),

    judged as (
        select *,
            is_axis and ways = 2 and fewer >= {{ rules.disagree.side_of_all }} * n
                and fewer >= {{ rules.disagree.smaller_of_speakers }} * spoke as is_split
        from spoken
    ),

    heard as (
        select subject_id,
            coalesce(list(code || ' ' || times order by times desc, code) filter (where case
                when is_axis then not is_split and times >= {{ rules.said.axis_of_all }} * n
                    and times >= {{ rules.said.axis_of_speakers }} * spoke
                else times >= greatest(least({{ rules.said.other_at_least }}, n), {{ rules.said.other_share }} * n)
            end), []) as said,
            coalesce(list(distinct axis order by axis) filter (where is_split), []) as disagrees
        from judged
        group by subject_id
    )

    select s.subject_id, c.level, coalesce(c.reviews, 0) as reviews, coalesce(c.pages, 0) as pages,
        coalesce(c.pages_without_year, 0) as pages_without_year, c.year_from,
        c.year_to, coalesce(h.said, []) as said, coalesce(h.disagrees, []) as disagrees, a.level as apart_level,
        a.reviews as apart_reviews, a.year_from as apart_year_from, a.year_to as apart_year_to,
        coalesce(a.sets_apart, []) as sets_apart
    from {{ subjects }} as s
    left join chosen as c using (subject_id)
    left join heard as h using (subject_id)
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
        where n.level is not null or e.level = 'kind'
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

{#- The words of a producer's name as spelled, in their order. -#}
{% macro house(name) -%}
    list_filter(string_split({{ normalise(name) }}, ' '), lambda w: w <> '')
{%- endmacro %}

{#- Its own words, and those many producers have: "Domaine X" and "Maison X" are two houses, "Michel Jean" is not "Jean
    Michel". -#}
{% macro house_name(words) -%}
    array_to_string(list_filter({{ words }}, lambda w: not list_contains(
        {{ var("recommendations")["matching"]["generic_words"] }}, w
    )), ' ')
{%- endmacro %}

{% macro house_kind(words) -%}
    list_sort(list_distinct(list_filter({{ words }}, lambda w: list_contains(
        {{ var("recommendations")["matching"]["generic_words"] }}, w
    ))))
{%- endmacro %}

{#- What of the words of a wine says which cru it is. -#}
{% macro cru_of(words) -%}
    list_filter({{ words }}, lambda w: w in ('premier', 'grand', 'cru'))
{%- endmacro %}

{#- What a wine is called, with its place: without the maker's words, the grape's and those that tell no two wines apart.
    One wine of two sources has the same. -#}
{% macro designation(words, others) -%}
    list_sort(list_distinct(list_transform(list_filter({{ words }}, lambda w: not list_contains({{ others }}, w)
        and not list_contains({{ var("same_wine_without") + var("portrait")["same_house"] }}, w)),
        lambda w: case when w = '1er' then 'premier' else w end)))
{%- endmacro %}
