-- What somebody has to look at or say, one row per question.
with items as (
    select
        'unmatched_appellation' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        null as bottle_id,
        null as photo_sha256,
        null as order_id,
        case
            when appellation_label is null then display_name || ' has no appellation on record.'
            else '"' || appellation_label || '" (' || display_name || ') is not an appellation the ontology knows.'
        end as detail
    from {{ ref('int_asked_wines') }}
    -- A name the ontology lacks can be added to it without the bottle, and puts the wine in dim_wines.
    where
        list_contains(questions, 'unmatched_appellation') and (appellation_label is not null or is_here)
    union all by name
    select
        'unknown_vintage' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        display_name || ' has neither a vintage nor NV on record, so '
        || case
            when window_source = 'none' then 'it has no drinking window.'
            else 'the peak years the owner stated cannot be compared with an ageing curve.'
        end as detail
    from {{ ref('int_asked_wines') }}
    where is_here and list_contains(questions, 'unknown_vintage')
    union all by name
    select
        'unknown_colour' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        'The colour of ' || display_name || ' is not on record, and its label does not tell'
        || case
            when len(place_colours) > 1
                then ': ' || place_name || ' can be '
                    || replace(array_to_string(place_colours[:-2], ', ') || ' or ' || place_colours[-1], 'rose', 'rosé')
            when len(place_colours) = 1
                then
                    ': ' || place_name || ' makes only ' || place_colours[1] || ' wine, of other grapes'
            else ''
        end
        || case
            when starts_with(colour_basis, 'likely')
                then '. Until it is stated, the wine counts as most likely ' || replace(colour, 'rose', 'rosé') || '.'
            else
                '. Until it' || case when grapes_basis <> 'stated' then ' or the grape' else '' end
                || ' is stated, the wine has '
                || coalesce(nullif(lacking, ''), 'only what was stated for it') || '.'
        end as detail
    from {{ ref('int_asked_wines') }}
    where is_here and list_contains(questions, 'unknown_colour')
    union all by name
    select
        'unknown_grape' as kind,
        case when list_contains(questions, 'unknown_grape') then 'blocks_enrichment' else 'check' end as severity,
        wine_id,
        {{ names_of('unknown_grapes') }} || ' (' || display_name || ') is not a grape the ontology knows'
        || case when list_contains(questions, 'unknown_grape') then ', so the wine has ' || lacking else '' end
        || '.' || coalesce(' ' || grape_note, '')
        || ' State the grape again as the label spells it, or add the name to the ontology.'
        || case
            when list_contains(questions, 'unknown_grape')
                then coalesce(' The ' || missing_peak_year || ' year of its peak would give a window too.', '')
            else ''
        end as detail
    from {{ ref('int_asked_wines') }}
    where is_here and unknown_grapes <> []
    union all by name
    select
        'grape_not_stated' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        'Nobody stated the grape of ' || display_name || ' (' || replace(colour, 'rose', 'rosé') || '), and '
        || place_name
        || ' does not tell it, so the wine has ' || lacking || '.'
        || coalesce(' The ' || missing_peak_year || ' year of its peak would give a window too.', '') as detail
    from {{ ref('int_asked_wines') }}
    where is_here and list_contains(questions, 'grape_not_stated')
    union all by name
    select
        'no_ageing_curve' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        'No ageing curve covers ' || display_name || ' (' || case when is_sparkling then 'sparkling ' else '' end
        || replace(colour, 'rose', 'rosé')
        || '), so it has no drinking window. State the first and the last year of its peak.'
            as detail
    from {{ ref('int_asked_wines') }}
    where is_here and list_contains(questions, 'no_ageing_curve')
    union all by name
    select
        'missing_peak_year' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        'The ' || missing_peak_year || ' year of the peak of ' || display_name || ' is missing: only '
        || a_stated_peak_year || ' was stated, as the '
        || case missing_peak_year when 'last' then 'first' else 'last' end
        || ' year, and no ageing curve gives the other, so it has no drinking window.' as detail
    from {{ ref('int_asked_wines') }}
    where is_here and list_contains(questions, 'missing_peak_year')
    union all by name
    select
        'contradictory_peak' as kind,
        'check' as severity,
        w.wine_id,
        'The peak years stated for ' || w.display_name || ' contradict '
        || case when least(c.stated_peak_start, c.stated_peak_end) < c.vintage then 'its vintage' else 'each other' end
        || ': '
        || concat_ws(' and ', c.stated_peak_start || ' as the first', c.stated_peak_end || ' as the last')
        || '. Left out: '
        || concat_ws(
            ' and ',
            case when c.peak_start is null then c.stated_peak_start end,
            case when c.peak_end is null then c.stated_peak_end end
        )
        || '. State both years again.' as detail
    from {{ ref('int_asked_wines') }} as w
    inner join {{ ref('int_wine_claims') }} as c on c.wine_id = w.wine_id
    where
        w.is_here
        and (c.peak_start is distinct from c.stated_peak_start or c.peak_end is distinct from c.stated_peak_end)
    union all by name
    select
        'published_windows_disagree' as kind,
        'check' as severity,
        w.wine_id,
        case
            when p.why_unused is not null
                then
                    'The drinking windows published for ' || w.display_name || ' are not used, because '
                    || p.why_unused || ': '
            else 'The peak stated for ' || w.display_name || ', ' || d.peak_start || ' to ' || d.peak_end
                || ', lies outside every published drinking window. The owner''s years stand. Published: '
        end
        || p.said || '.' as detail
    from {{ ref('int_asked_wines') }} as w
    inner join {{ ref('int_published_windows') }} as p on p.wine_id = w.wine_id
    inner join {{ ref('int_drink_windows') }} as d on d.wine_id = w.wine_id
    where
        w.is_here
        and (
            p.why_unused is not null
            or (d.window_source = 'owner_override' and (d.peak_end < p.span[1] or d.peak_start > p.span[4]))
        )
    union all by name
    select
        'page_of_another_producer' as kind,
        'check' as severity,
        w.wine_id,
        'Nothing is used of what these pages say of ' || w.display_name || ', because they name '
        || case
            when w.producer is null then 'different producers'
            else 'another producer than ' || w.producer
        end
        || ': '
        || array_to_string(list_sort(list(distinct '"' || replace(p.maker, '"', '''') || '" (' || p.url || ')')), '; ')
        || '. Look at the label, and say who made it.' as detail
    from {{ ref('int_asked_wines') }} as w
    inner join {{ ref('int_page_makers') }} as p on p.wine_id = w.wine_id
    where w.is_here and p.is_of_another
    group by w.wine_id, w.display_name, w.producer
    union all by name
    select
        'pages_disagree' as kind,
        'check' as severity,
        w.wine_id,
        'Pages say different things about ' || w.display_name || ', so none of it is used. '
        || string_agg(
            case p.fact
                when 'appellation_label' then 'Place'
                when 'abv' then 'Alcohol, percent'
                when 'grape_shares' then 'Shares of the grapes'
                else upper(p.fact[1]) || p.fact[2:]
            end || ': ' || p.said, '; ' order by p.fact
        ) || '. Look at the label.' as detail
    from {{ ref('int_page_disputes') }} as p
    inner join {{ ref('int_asked_wines') }} as w on p.wine_id = w.wine_id
    group by w.wine_id, w.display_name
    union all by name
    select
        'page_contradicts' as kind,
        'check' as severity,
        w.wine_id,
        'What is on record of ' || w.display_name || ' stands, but a page says otherwise: '
        || string_agg(p.otherwise || ' (' || p.page || ')', '; ' order by p.page, p.otherwise)
        || '. Look at the label.' as detail
    from {{ ref('int_page_contradictions') }} as p
    inner join {{ ref('int_asked_wines') }} as w on p.wine_id = w.wine_id
    group by w.wine_id, w.display_name
    union all by name
    select
        'contradictory_event' as kind,
        'check' as severity,
        c.wine_id,
        c.bottle_id,
        coalesce(w.display_name, 'A bottle') || ' (bottle ' || c.bottle_id || ') is recorded as ' || c.said || '. '
        || case
            when c.was_never_acquired
                then
                    'It was never acquired, so it is left out of the cellar. Add its acquired '
                    || 'event, or add these again with the right bottle_id'
            when c.disputed is not null
                then 'Did the bottle come? Until somebody says otherwise it ' || {{ order_came_to('c.disputed') }}
                    || ', and the rest is left out. Add the wrong event again as corrected to take it back'
            when c.has_not_arrived
                then
                    'What happens to a bottle that is not here is left out. Record that it arrived, '
                    || 'or add these again with the right bottle_id'
            when c.counts
                then
                    'It counts all the same, but one of the dates is wrong. Add that event again with '
                    || 'the right one'
            else
                'What cannot have happened is left out. Add the wrong event again as it should have '
                || 'been, or as corrected to take it back'
        end
        || ', under the same event_id: of two lines with one id the later counts.' as detail
    from {{ ref('int_contradicted_bottles') }} as c
    left join {{ ref('int_wine_enriched') }} as w on w.wine_id = c.wine_id
    union all by name
    select
        'mistake_in_doubt' as kind,
        'check' as severity,
        bottle_id,
        'Bottle ' || bottle_id || coalesce(' of ' || wine_id, '')
        || ' was taken back as entered by mistake, and this was written after that: '
        || entries
        || '. None of it counts. If there was such a bottle, bring it back with bring_back_bottle.' as detail
    from {{ ref('int_mistakes_in_doubt') }}
    union all by name
    select
        'note_without_bottle' as kind,
        'check' as severity,
        bottle_id,
        'Bottle ' || bottle_id || ' is not on record, but has a tasting note, which is left out (note_id '
        || string_agg(note_id, ', ' order by note_id)
        || '). Add its acquired event, or add the note again with the right bottle_id,'
        || ' under the same note_id: of two lines with one id the later counts.' as detail
    from {{ ref('raw_tasting_notes') }} as n
    where
        {{ stands("n.taken_back") }}
        and bottle_id is not null  -- a note about a wine drunk elsewhere
        and not exists (select 1 from {{ ref('int_bottles') }} as b where b.bottle_id = n.bottle_id)
        and not exists (select 1 from {{ ref('int_mistaken_bottles') }} as m where m.bottle_id = n.bottle_id)
    group by bottle_id
    union all by name
    select
        'grape_not_authorised' as kind,
        'check' as severity,
        w.wine_id,
        w.display_name || ': ' || string_agg(o.name, ', ' order by o.name)
        || ' is not in the EU register''s list of grapes for ' || n.name || '.' as detail
    from {{ ref('int_asked_wines') }} as w
    inner join {{ ref('dim_appellations') }} as n on w.appellation_id = n.appellation_id
    cross join unnest(w.grapes) as s (grape_id)
    inner join {{ ref('ontology_grapes') }} as o on s.grape_id = o.grape_id
    -- A list with gaps says nothing of a grape that isn't in it, and an American viticultural area has none.
    where
        w.is_here
        and w.grapes_basis = 'stated'
        and n.prescribed_is_complete
        and not o.is_blend
        and not list_contains(n.prescribed_grapes, s.grape_id)
        and not exists (
            select 1
            from {{ ref('ontology_short_names') }} as m
            where m.grape_id = s.grape_id and list_contains(n.prescribed_grapes, m.may_mean)
        )
    group by w.wine_id, w.display_name, n.name
    union all by name
    select
        'unplaced_bottle' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no storage unit.' as detail
    from {{ ref('mart_cellar_current') }}
    where storage_unit is null
    union all by name
    select
        'storage_name_taken' as kind,
        'check' as severity,
        storage_unit,
        storage_unit || ' and ' || name_taken_by || ' were both named "' || stated_name || '". ' || name_taken_by
        || ' got the name last and has it; give ' || storage_unit || ' another one.' as detail
    from {{ ref('int_storage_units') }}
    where name_taken_by is not null
    union all by name
    select
        'missing_price' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no purchase price.' as detail
    from {{ ref('mart_cellar_current') }}
    where purchase_price_usd is null
    union all by name
    select
        'missing_merchant' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no shop.' as detail
    from {{ ref('mart_cellar_current') }}
    where merchant is null
    union all by name
    select
        'no_photo' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no photo.' as detail
    from {{ ref('mart_cellar_current') }}
    where photo_sha256 is null
    union all by name
    -- Two photos of a shelf or of a glass look alike without being the same bottle. The question matters while
    -- either of the two bottles is on record as being here.
    select
        'near_duplicate_photo' as kind,
        'check' as severity,
        wine_id,
        bottle_id,
        photo_sha256,
        'The photo of ' || coalesce(labels, 'a bottle nobody could read') || ' looks like an earlier one ('
        || left(near_duplicate_of, 12) || '): the same bottle twice?' as detail
    from {{ ref('int_asked_photos') }}
    where
        near_duplicate_of is not null and not is_like_no_bottle
        and not is_of_a_drink
        and photo_role not in ('shelf_scan', 'pour_color')
        and not shows_no_wine and not (is_of_the_gone and is_like_the_gone)
    union all by name
    select
        'unread_photo' as kind,
        case when extraction_status = 'skipped' then 'missing_detail' else 'check' end as severity,
        wine_id,
        bottle_id,
        photo_sha256,
        case extraction_status
            when 'read'
                then
                    coalesce(cast(unread_bottles as varchar), 'Some')
                    || ' of the bottles in this group photo had no label that could be read.'
            when 'illegible' then 'Nothing could be read in this ' || photo_role || ' photo.'
            when 'refused' then 'The model declined to read this ' || photo_role || ' photo.'
            when 'failed' then 'Reading this ' || photo_role || ' photo failed; it can be read again.'
            else 'This ' || photo_role || ' photo was not read.'
        end as detail
    from {{ ref('int_asked_photos') }}
    -- The bottles nobody could read are on no record, so they are asked about even when the others are gone.
    where
        (extraction_status <> 'read' and not is_of_the_gone)
        or (extraction_status = 'read' and photo_role = 'haul_group' and coalesce(unread_bottles, 1) > 0)
    union all by name
    select
        'missing_producer' as kind,
        'check' as severity,
        l.photo_sha256,
        'No producer could be read on the label of '
        || coalesce(string_agg(
            nullif(concat_ws(' ', l.vintage, l.appellation_label, l.cuvee), ''), '; ' order by l.label_number
        ), 'a wine')
        || ', so no wine was recorded. Who made it? Send the photo again with the producer.' as detail
    from {{ ref('stg_extractions') }} as l
    inner join {{ ref('raw_bottle_photos') }} as f on l.photo_sha256 = f.photo_sha256
    inner join {{ ref('raw_label_purposes') }} as p
        on l.photo_sha256 = p.photo_sha256 and l.label_number = p.photo_label
    -- Of a wine the owner has, had or drank. Once somebody said who made it, or which bottle or tasting it is of,
    -- an event, a tasting or a statement about a wine names the label. The number counts for the reading on record:
    -- an earlier one had its own. An event without one is of a photo that was sent as one of a bottle, so all that
    -- is on it is of that bottle.
    where
        l.producer is null
        and l.not_wine is null
        and p.purpose not in ('looking', 'ordered')
        and not exists (
            select 1
            from {{ ref('raw_bottle_events') }} as e
            where
                e.photo_sha256 = l.photo_sha256
                and (e.photo_label is null or (e.photo_label = l.label_number and e.recorded_at > f.ingested_at))
        )
        and not exists (
            select 1
            from {{ ref('raw_wine_records') }} as r
            where
                r.photo_sha256 = l.photo_sha256
                and r.photo_label = l.label_number
                and r.recorded_at > f.ingested_at
        )
    group by l.photo_sha256
    union all by name
    select
        'overdue_order' as kind,
        'check' as severity,
        b.order_id,
        count(*) || case when count(*) = 1 then ' bottle' else ' bottles' end || ' on order'
        || coalesce(' from ' || min(b.merchant), '') || coalesce(' since ' || min(b.purchase_date), '') || ' ('
        || string_agg(distinct w.display_name, '; ' order by w.display_name) || ') should have come by '
        || max(b.expected_by)
        || '. Did they? Record the arrival, a cancellation, or when it is expected now.' as detail
    from {{ ref('int_bottles') }} as b
    left join {{ ref('int_wine_enriched') }} as w on b.wine_id = w.wine_id
    where b.status = 'on_order'
    group by b.order_id
    having max(b.expected_by) < date '{{ var("as_of") }}'
)

select
    kind || ':' || coalesce(photo_sha256, bottle_id, order_id, wine_id, storage_unit) as item_id,
    kind,
    severity,
    wine_id,
    bottle_id,
    photo_sha256,
    order_id,
    detail
from items
