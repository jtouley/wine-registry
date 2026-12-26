{#- What stored reviews say of each wine of `subjects`, put together in steps. mart_wine_summaries asks it of the cellar's
    wines, each step a model of its own (int_portrait_*); wine_registry.portrait asks it of a wine that look_up_wine found, with
    the same steps in one query. So a step takes relations by name and needs no var.

    reviews: the shape of mart_review_words. subjects: subject_id, maker_key, core, place_words, place_key, at_country,
    colour, grapes (stated), kind_grape, vintage, house_name, house_kind, at_place (the appellation: what maker and kind go by). name is what the wine is called; core the same with its place; place_words the place.
    rules: `portrait` of config/search.yaml.

    A level is used alone, the closest that has enough: levels are never mixed. -#}

{#- Step 1: the reviews of the wine's maker, from its place or without one, in the wine's colour. -#}
{% macro portrait_house(reviews, subjects) -%}
    with housed as (
        select
            s.subject_id,
            s.vintage as wanted_year,
            s.colour as wanted_colour,
            s.grapes,
            s.kind_grape,
            s.name as asked_name,
            s.core as wanted_core,
            s.place_words as wanted_place_words,
            r.reference_id,
            r.core,
            r.place_words,
            r.vintage,
            r.colour,
            r.grape_id,
            r.has_text,
            r.codes,
            s.at_place is null or r.place_key = s.at_place or starts_with(r.place_key, s.at_place || ' → ') as within,
            coalesce(r.house_kind = s.house_kind, false) as is_spelled,
            array_to_string(r.house_kind, ' ') as spelling
        from {{ subjects }} as s
        inner join {{ reviews }} as r on s.maker_key = r.maker_key
        where
            (within or r.place_key is null or starts_with(s.place_key, r.place_key || ' → '))
            -- Another spelling of the house: one only leaves out what the other says ("Chateau X", "X").
            and r.house_name = s.house_name
            and (list_has_all(r.house_kind, s.house_kind) or list_has_all(s.house_kind, r.house_kind))
        window of_subject as (partition by s.subject_id)
        -- Houses of one name are not one house: the wine's own spelling first, else the one other that may be it.
        qualify
            case
                when bool_or(is_spelled) over of_subject then is_spelled
                else min(spelling) over of_subject = max(spelling) over of_subject
            end
    )

    -- A maker may sell one name in two colours: only the wine's own, and none when that is not known and they differ.
    select *
    from housed
    qualify
        case
            when wanted_colour is not null then colour = wanted_colour
            else
                colour is not null
                and min(coalesce(colour, '?')) over (partition by subject_id)
                = max(coalesce(colour, '?')) over (partition by subject_id)
        end
{%- endmacro %}

{#- Step 2: which review speaks of what: this very wine and year, its other years, the maker's other wines, or the same grape
    from the same place by others. extra: further evidence as subject_id, level, source_id, vintage, codes. -#}
{% macro portrait_evidence(house, reviews, subjects, extra=none) -%}
    with matched as (
        select
            *,
            list_filter(core, lambda w: not list_contains(place_words, w)) as own_name,
            min(coalesce(grape_id, '?')) over (partition by subject_id)
            = max(coalesce(grape_id, '?')) over (partition by subject_id) as one_grape,
            -- A name of maker and place alone is the wine only with its one stated grape, or when all the maker's wines there
            -- agree: the wine that is named after a place may be of another grape.
            coalesce(
                (wanted_core = core or (len(asked_name) > 0 and asked_name = own_name))
                -- A premier or grand cru is not the wine of the village, whichever of the two says so.
                and {{ cru_of("wanted_core") }} = {{ cru_of("core") }}
                and case
                    when len(list_filter(asked_name, lambda w: not list_contains(wanted_place_words, w))) > 0
                        then len(grapes) = 0 or grape_id is null or list_contains(grapes, grape_id)
                    when len(grapes) > 0 then len(grapes) = 1 and list_contains(grapes, grape_id)
                    else one_grape and grape_id is not null
                end,
                false
            ) as is_same
        from {{ house }}
    )

    -- Without a year, the reviews that name none are this very wine's.
    select
        subject_id,
        case when vintage is not distinct from wanted_year then 'year' else 'wine' end as level,
        reference_id as source_id,
        vintage,
        codes,
        false as is_page
    from matched
    where is_same and has_text
    union all by name
    select
        subject_id,
        'maker' as level,
        reference_id as source_id,
        vintage,
        codes,
        false as is_page
    from matched
    where not is_same and has_text and within and (kind_grape is null or grape_id = kind_grape)
    union all by name
    select
        s.subject_id,
        'kind' as level,
        r.reference_id as source_id,
        r.vintage,
        r.codes,
        false as is_page
    from {{ subjects }} as s
    inner join {{ reviews }} as r on s.kind_grape = r.grape_id and s.colour = r.colour
    where
        r.has_text
        and not s.at_country
        and r.maker_key is distinct from s.maker_key
        and (r.place_key = s.at_place or starts_with(r.place_key, s.at_place || ' → '))
    {%- if extra %}
    union all by name
    select
        subject_id,
        level,
        source_id,
        vintage,
        codes,
        true as is_page
    from {{ extra }}
    {%- endif %}
{%- endmacro %}

{#- Step 3: the closest level that has enough, with how many speak there and of which years. -#}
{% macro portrait_level(evidence, rules) -%}
    select
        subject_id,
        level,
        cast(count(distinct source_id) filter (where not is_page) as integer) as reviews,
        cast(count(distinct source_id) filter (where is_page) as integer) as pages,
        cast(count(distinct source_id) filter (where is_page and vintage is null) as integer) as pages_without_year,
        cast(min(vintage) as integer) as year_from,
        cast(max(vintage) as integer) as year_to
    from {{ evidence }}
    group by subject_id, level
    having
        reviews + pages >= case level
            {%- for level, enough in rules.enough.items() %}
            when '{{ level }}' then {{ enough }}
            {%- endfor %}
        end
    qualify row_number() over (
        partition by subject_id order by list_position(['year', 'wine', 'maker', 'kind'], level) asc, level asc
    ) = 1
{%- endmacro %}

{#- Step 4: what is said there: how often each code, or that they disagree on an axis. Nobody asks a white for its tannin:
    words like "structured" are not meant so there. -#}
{% macro portrait_said(evidence, chosen, subjects, rules) -%}
    with spoken as (
        select
            e.subject_id,
            u.code,
            cast(count(distinct e.source_id) as integer) as times,
            c.reviews + c.pages as n,
            right(u.code, 1) in ('+', '-') as is_axis,
            case when right(u.code, 1) in ('+', '-') then u.code[:-2] else u.code end as axis,
            sum(count(distinct e.source_id)) over sides as spoke,
            min(count(distinct e.source_id)) over sides as fewer,
            count(*) over sides as ways,
            is_axis
            and ways = 2
            and fewer >= {{ rules.disagree.side_of_all }} * n
            and fewer >= {{ rules.disagree.smaller_of_speakers }} * spoke as is_split
        from {{ evidence }} as e
        inner join {{ chosen }} as c on e.subject_id = c.subject_id and e.level = c.level
        inner join {{ subjects }} as s on e.subject_id = s.subject_id
        cross join unnest(e.codes) as u (code)
        where not (u.code in ('tannin+', 'tannin-') and coalesce(s.colour, '') in ('white', 'rose'))
        group by e.subject_id, u.code, c.reviews, c.pages
        window sides as (
            partition by e.subject_id, case when right(u.code, 1) in ('+', '-') then u.code[:-2] else u.code end
        )
    )

    select
        subject_id,
        coalesce(
            list(code || ' ' || times order by times desc, code asc) filter (
                where case
                    when is_axis
                        then
                            not is_split
                            and times >= {{ rules.said.axis_of_all }} * n
                            and times >= {{ rules.said.axis_of_speakers }} * spoke
                    else times >= greatest(least({{ rules.said.other_at_least }}, n), {{ rules.said.other_share }} * n)
                end
            ), []
        ) as said,
        coalesce(list(distinct axis order by axis) filter (where is_split), []) as disagrees
    from spoken
    group by subject_id
{%- endmacro %}

{#- Step 5: the reviews that can set a wine apart from its kind, beside those of the kind: of the closest of `wine` and `maker`
    that has enough, with how many reviews and of which years. The maker's other wines speak only where nothing is stored of
    the wine itself. The kind is without the maker, as it was measured by scripts/measure_portrait.py --apart. -#}
{% macro portrait_sides(evidence, rules) -%}
    with nearest as (
        select
            o.subject_id,
            o.level,
            cast(count(distinct o.source_id) as integer) as reviews,
            cast(min(o.vintage) as integer) as year_from,
            cast(max(o.vintage) as integer) as year_to
        from {{ evidence }} as o
        where
            not o.is_page
            and (
                o.level = 'wine'
                or (
                    o.level = 'maker'
                    and not exists (
                        select 1
                        from {{ evidence }} as e
                        where e.subject_id = o.subject_id and e.level in ('year', 'wine')
                    )
                )
            )
        group by o.subject_id, o.level
        having count(distinct o.source_id) >= {{ rules.apart.at_least }}
    )

    select
        n.subject_id,
        n.level,
        n.reviews,
        n.year_from,
        n.year_to,
        e.level = 'kind' as is_kind,
        e.codes
    from nearest as n
    inner join {{ evidence }} as e on n.subject_id = e.subject_id and e.level in (n.level, 'kind')
    where not e.is_page
{%- endmacro %}

{#- Step 6: the words that set it apart: said of the wine clearly more often than of its kind. -#}
{% macro portrait_apart(sides, rules) -%}
    with sizes as (
        select
            subject_id,
            count(*) filter (where is_kind) as of_kind,
            count(*) filter (where not is_kind) as of_wine
        from {{ sides }}
        group by subject_id
    ),

    words as (
        select
            s.subject_id,
            s.level,
            s.reviews,
            s.year_from,
            s.year_to,
            u.code,
            count(*) filter (where s.is_kind) as of_kind,
            count(*) filter (where not s.is_kind) as of_wine
        from {{ sides }} as s
        cross join unnest(s.codes) as u (code)
        where contains(u.code, ':')
        group by s.subject_id, s.level, s.reviews, s.year_from, s.year_to, u.code
    )

    select
        w.subject_id,
        w.level,
        w.reviews,
        w.year_from,
        w.year_to,
        list(w.code order by w.of_wine desc, w.code asc) as sets_apart
    from words as w
    inner join sizes as z on w.subject_id = z.subject_id
    where
        z.of_kind >= {{ rules.enough["kind"] }}
        and w.of_wine >= {{ rules.apart.at_least }}
        and (w.of_wine + {{ rules.apart.prior }} * w.of_kind / z.of_kind) / (z.of_wine + {{ rules.apart.prior }})
        >= greatest(
            {{ rules.apart.times }} * w.of_kind / z.of_kind, w.of_kind / z.of_kind + {{ rules.apart.above }}
        )
    group by w.subject_id, w.level, w.reviews, w.year_from, w.year_to
{%- endmacro %}

{#- Step 7: the portrait of every subject, also of one that nothing is stored of. -#}
{% macro portrait_whole(subjects, chosen, said, apart) -%}
    select
        s.subject_id,
        s.vintage,
        c.level,
        coalesce(c.reviews, 0) as reviews,
        coalesce(c.pages, 0) as pages,
        coalesce(c.pages_without_year, 0) as pages_without_year,
        c.year_from,
        c.year_to,
        coalesce(h.said, []) as said,
        coalesce(h.disagrees, []) as disagrees,
        a.level as apart_level,
        a.reviews as apart_reviews,
        a.year_from as apart_year_from,
        a.year_to as apart_year_to,
        coalesce(a.sets_apart, []) as sets_apart
    from {{ subjects }} as s
    left join {{ chosen }} as c on s.subject_id = c.subject_id
    left join {{ said }} as h on s.subject_id = h.subject_id
    left join {{ apart }} as a on s.subject_id = a.subject_id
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

{#- The words of a maker that other makers don't share, else all it has. One maker of two sources has the same key. -#}
{% macro own_words(producer_words) -%}
    coalesce(
        nullif(list_filter({{ producer_words }}, lambda w: not list_contains(
            {{ var("recommendations")["matching"]["generic_words"] }}, w
        )), []), {{ producer_words }}
    )
{%- endmacro %}

{% macro maker_key(producer_words, producer) -%}
    array_to_string(list_sort({{ own_words(producer_words) }}), ' ') || {{ other_letters(producer) }}
{%- endmacro %}
