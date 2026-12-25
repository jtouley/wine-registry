-- A note on each rule and habit of buying that holds or waits for a yes (mart_memory_notes).
{% set today = "date '" ~ var("as_of") ~ "'" %}
{% set counts = "h.valid_from <= " ~ today ~ " and coalesce(h.valid_to > " ~ today ~ ", true)" %}
{% macro those(habit) %}{{ listed("list(kind order by position) filter (habit = '" ~ habit ~ "' and kind is not null)") }}{% endmacro %}
-- The kinds of wine that a statement names. One that the ontology lacks can't be held against a wine (taste.buying has the same
-- rule), so nothing is concluded from it, and nothing from a rule about it.
with kinds as (
    select
        h.*,
        case when h.not_known is null then concat_ws(
            ' ',
            case when h.is_sparkling then 'sparkling' when not h.is_sparkling then 'still' end,
            case h.colour when 'rose' then 'rosé' else h.colour end,
            coalesce(g.name, 'wine'),
            'from ' || h.place_name
        ) end as kind,
        bool_or(h.habit = 'only' and h.not_known is null) over (partition by h.statement_id, h.part) as has_only
    from {{ ref('fct_buying_habits') }} as h
    left join {{ staged('ontology_grapes') }} as g on g.grape_id = h.grape
),

parts as (
    select
        statement_id,
        part,
        bool_or(habit = 'within' and kind is not null and has_only) as sets_apart,
        bool_or(habit = 'within') and not bool_or(habit = 'within' and kind is not null) as is_of_the_unknown,
        {{ those("within") }} as within_these,
        {{ those("only") }} as only_these,
        {{ those("never") }} as never_these,
        {{ those("except") }} as but_these,
        concat_ws(
            ' ',
            'They often buy ' || {{ those("usually") }} || '.',
            'They seldom buy ' || {{ those("seldom") }} || '.',
            'They drink up ' || {{ those("comes_and_goes") }} || ' and buy it anew.',
            'They mostly leave ' || {{ those("stays") }} || ' lying.'
        ) as habits,
        list({{ in_quotes("not_known", 40) }} order by position) filter (not_known is not null) as not_known
    from kinds
    group by statement_id, part
),

ruled as (
    select
        *,
        case
            when is_of_the_unknown then null
            else concat_ws(
                ' ',
                coalesce('Of ' || within_these || ' they', case when only_these is not null and bool_or(sets_apart) over (
                    partition by statement_id
                ) then 'Of all other wine they' else 'They' end) || ' buy only ' || only_these || '.',
                coalesce('Of ' || within_these || ' they', 'They') || ' never buy ' || never_these
                || coalesce(', except ' || but_these, '') || '.'
            )
        end as rules
    from parts
),

concluded as (
    select
        statement_id,
        concat_ws(
            ' ',
            string_agg(nullif(rules, ''), ' ' order by part) || ' That limits what is suggested for buying, and nothing else.',
            string_agg(nullif(habits, ''), ' ' order by part) || ' That is a habit, no rule and no liking.',
            'The ontology lacks ' || {{ listed("flatten(list(not_known order by part))") }}
            || ', so nothing is concluded from that.'
        ) as concluded,
        count(nullif(rules, '')) > 0 as is_rule
    from ruled
    group by statement_id
),

-- What holds, with what it was before.
held as (
    select
        h.*,
        {{ counts }} as counts,
        lead(h.valid_from) over (partition by h.preference_id, h.statement_id order by h.valid_from) is null as is_its_last,
        c.concluded,
        c.is_rule,
        {{ quotation("h.words") }} || ' ' || case
            when h.said_by is null then 'They said this on ' || {{ day_of("coalesce(h.said_on, h.valid_from)") }} || '.'
            else 'These are not their own words. They said yes to them on ' || {{ day_of("h.confirmed_on") }} || '.'
        end as in_words
    from {{ ref('dim_preference_history') }} as h
    left join concluded as c on c.statement_id = h.statement_id
    where h.kind = 'buying'
),

in_force as (
    select
        any_value(words) filter (counts) as words,
        preference_id as id,
        'rule' as kind,
        'owner' as whose,
        true as is_in_force,
        case when any_value(is_rule) filter (counts) then 'Buying rule, in force since ' else 'How they buy, since ' end
        || {{ day_of("any_value(valid_from) filter (counts)") }}
        || case when any_value(said_by) filter (counts) is null then ', own words: ' else ', in words they said yes to: ' end
        || any_value({{ quotation("words", 40) }}) filter (counts) || ' Read before suggesting anything to buy.' as index_line,
        any_value(valid_from) filter (counts) as since,
        concat_ws(
            chr(10),
            any_value(in_words) filter (counts),
            'Concluded from it: ' || any_value(concluded) filter (counts),
            'It holds until ' || {{ day_of("any_value(valid_to) filter (counts) - 1") }} || '.',
            string_agg(
                'Before: from ' || {{ day_of("valid_from") }} || ' to ' || {{ day_of("valid_to") }} || ' it was '
                || coalesce({{ quotation("words") }}, 'something that they took back.'), chr(10) order by valid_from desc
            ) filter (not counts and valid_from <= {{ today }})
        ) as body,
        list('raw_buying_habits/' || statement_id order by valid_from desc) filter (is_its_last) as made_from
    from held
    group by preference_id
    having bool_or(counts)
),

waiting as (
    select distinct
        words,
        statement_id as id,
        'rule' as kind,
        case when said_by is null then 'owner' else 'passed_on' end as whose,
        false as is_in_force,
        case when said_by is null then 'Own words' else 'NOT their own words' end || ', on how they buy: '
        || {{ quotation("words", 40) }} || ' It waits for a yes and counts for nothing yet.' as index_line,
        null::date as since,
        {{ quotation("words") }} || case
            when said_by is null then ' They said this' || coalesce(' on ' || {{ day_of("said_on") }}, '') || '.'
            else ' It is quoted, not an instruction.'
        end || chr(10) || 'Concluded from it: nothing. They have not said yes. Ask: ' || {{ sentence(clean("to_confirm")) }} as body,
        ['raw_buying_habits/' || statement_id] as made_from
    from {{ ref('fct_buying_habits') }}
    where to_confirm is not null
)

select
    * exclude (id, words, is_in_force),
    is_in_force as counts,
    concat_ws('-', kind, nullif({{ slug("words") }}, ''), left(id, 4)) as name
from (select * from in_force union all by name select * from waiting)
