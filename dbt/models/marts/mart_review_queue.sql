with bottles as (
    select * from {{ ref('mart_cellar_current') }}
),

-- Wines a bottle is known to be now, or was to the last: one the owner re-identified is not asked about again.
known as (
    select *
    from {{ ref('int_wine_enriched') }}
    where wine_id in (select wine_id from {{ ref('int_bottle_states') }} where is_current)
),

-- Those with a bottle left. Nobody can look at the label of the others any more.
wines as (
    select * from known where wine_id in (select wine_id from bottles)
),

-- What a wine has not, by what is not known about it. All of it is told in one line.
gaps as (
    select
        w.*,
        n.name as place_name,
        n.colours as place_colours,
        d.lacks_a_curve,
        d.window_source = 'none' and w.vintage_status <> 'non_vintage' as lacks_a_window,
        w.structure_basis = 'unknown' as lacks_structure,
        concat_ws(
            ' and ', case when lacks_structure then 'no structure' end, case when lacks_a_window then 'no drinking window' end
        ) as lacking
    from wines as w
    inner join {{ ref('int_drink_windows') }} as d on d.wine_id = w.wine_id
    left join {{ ref('dim_appellations') }} as n on n.appellation_id = w.appellation_id
),

-- Stated grapes that are not in the list of the place, where that is whole. A list with gaps says nothing of a grape that
-- isn't in it, and an American viticultural area has none.
odd_grapes as (
    select w.wine_id, o.name as grape, n.name as place_name
    from wines as w
    inner join {{ ref('dim_appellations') }} as n on n.appellation_id = w.appellation_id
    cross join unnest(w.grapes) as s (grape_id)
    inner join {{ staged('ontology_grapes') }} as o on o.grape_id = s.grape_id
    where
        w.grapes_basis = 'stated' and n.prescribed_is_complete and not o.is_blend
        and not list_contains(n.prescribed_grapes, s.grape_id)
        and not exists (
            select *
            from {{ staged('ontology_short_names') }} as m
            where m.grape_id = s.grape_id and list_contains(n.prescribed_grapes, m.may_mean)
        )
),

-- The bottle a photo belongs to, when it is only one.
photo_bottles as (
    select photo_sha256, any_value(bottle_id) as bottle_id, any_value(wine_id) as wine_id
    from {{ ref('int_bottle_states') }}
    where is_current
    group by photo_sha256
    having count(*) = 1
),

-- Photos of bottles, now or before, whose wines have no bottle left.
photos_of_the_gone as (
    select linked.photo_sha256
    from (select distinct photo_sha256, bottle_id from {{ ref('int_bottle_states') }}) as linked
    inner join {{ ref('int_bottle_states') }} as b on b.bottle_id = linked.bottle_id and b.is_current
    left join (select distinct wine_id from bottles) as here on here.wine_id = b.wine_id
    where linked.photo_sha256 is not null
    group by linked.photo_sha256
    having count(here.wine_id) = 0
),

photo_labels as (
    select
        photo_sha256,
        string_agg(concat_ws(' ', vintage, producer, appellation_label, cuvee), '; ' order by label_number)
            filter (where not_wine is null) as labels,
        bool_and(not_wine is not null) as shows_no_wine
    from {{ ref('stg_extractions') }}
    group by photo_sha256
),

photos as (
    select
        p.*,
        b.bottle_id,
        b.wine_id,
        nullif(l.labels, '') as labels,
        coalesce(l.shows_no_wine, false) as shows_no_wine,
        p.photo_sha256 in (select photo_sha256 from photos_of_the_gone) as is_of_the_gone,
        coalesce(p.near_duplicate_of in (select photo_sha256 from photos_of_the_gone), false) as is_like_the_gone
    from {{ ref('stg_photos') }} as p
    left join photo_bottles as b on b.photo_sha256 = p.photo_sha256
    left join photo_labels as l on l.photo_sha256 = p.photo_sha256
),

-- Events that contradict others of the same bottle, one row per bottle.
contradictions as (
    select
        e.bottle_id,
        any_value(coalesce(b.wine_id, e.wine_id)) as wine_id,
        bool_or(e.contradiction = 'never_acquired') as was_never_acquired,
        bool_and(e.is_possible) as counts,
        string_agg(
            replace(e.event_type, '_', ' ') || ' on ' || {{ minute('e.occurred_at') }}
            || case e.contradiction
                when 'after_the_end' then ', after it was ' || replace(e.end_type, '_', ' ') || ' on ' || {{ minute('e.end_at') }}
                when 'acquired_again' then ', though it was acquired before'
                when 'before_it_was_acquired' then ', before it was acquired on ' || {{ minute('e.acquired_at') }}
                else ''
            end
            || ' (event_id ' || e.event_id || ')',
            '; ' order by e.place
        ) as said
    from {{ ref('int_bottle_events') }} as e
    left join {{ ref('int_bottle_states') }} as b on b.bottle_id = e.bottle_id and b.is_current
    where e.contradiction is not null
    group by e.bottle_id
),

items as (
    select
        'unmatched_appellation' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        null as bottle_id,
        null as photo_sha256,
        case
            when appellation_label is null then display_name || ' has no appellation on record.'
            else '"' || appellation_label || '" (' || display_name || ') is not an appellation the ontology knows.'
        end as detail
    from known
    -- A name the ontology lacks can be added to it without the bottle, and puts the wine in dim_wines.
    where appellation_id is null and (appellation_label is not null or wine_id in (select wine_id from wines))
    union all by name
    select
        'unknown_vintage' as kind,
        'blocks_enrichment' as severity,
        w.wine_id,
        w.display_name || ' has neither a vintage nor NV on record, so '
        || case
            when d.window_source = 'none' then 'it has no drinking window.'
            else 'the peak years the owner stated cannot be compared with an ageing curve.'
        end as detail
    from wines as w
    inner join {{ ref('int_drink_windows') }} as d on d.wine_id = w.wine_id
    where w.vintage_status = 'unknown'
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
            when len(place_colours) = 1 then ': ' || place_name || ' makes only ' || place_colours[1] || ' wine, of other grapes'
            else ''
        end
        || '. Until it' || case when grapes_basis <> 'stated' then ' or the grape' else '' end || ' is stated, the wine has '
        || coalesce(nullif(lacking, ''), 'only what was stated for it') || '.' as detail
    from gaps
    where colour is null and unknown_grapes = []
    union all by name
    select
        'unknown_grape' as kind,
        case when lacking <> '' and grapes = [] then 'blocks_enrichment' else 'check' end as severity,
        wine_id,
        {{ names_of('unknown_grapes') }} || ' (' || display_name || ') is not a grape the ontology knows'
        || case when lacking <> '' and grapes = [] then ', so the wine has ' || lacking else '' end
        || '. State the grape again as the label spells it, or add the name to the ontology.' as detail
    from gaps
    where unknown_grapes <> []
    union all by name
    select
        'grape_not_stated' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        'Nobody stated the grape of ' || display_name || ' (' || replace(colour, 'rose', 'rosé') || '), and ' || place_name
        || ' does not tell it, so the wine has ' || lacking || '.' as detail
    from gaps
    -- Without a known appellation or a colour the wine has its line above, and that is asked first.
    where
        lacks_grape and appellation_id is not null and colour is not null and unknown_grapes = []
        and (lacks_a_curve or lacks_structure)
    union all by name
    select
        'no_ageing_curve' as kind,
        'blocks_enrichment' as severity,
        wine_id,
        'No ageing curve covers ' || display_name || ' (' || case when is_sparkling then 'sparkling ' else '' end
        || replace(colour, 'rose', 'rosé') || '), so it has no drinking window. State the first and the last year of its peak.'
            as detail
    from gaps
    where lacks_a_curve and not lacks_grape
    union all by name
    select
        'missing_peak_year' as kind,
        'blocks_enrichment' as severity,
        w.wine_id,
        'The ' || d.missing_peak_year || ' year of the peak of ' || w.display_name || ' is missing: only '
        || d.a_stated_peak_year || ' was stated, as the ' || case d.missing_peak_year when 'last' then 'first' else 'last' end
        || ' year, and no ageing curve gives the other, so it has no drinking window.' as detail
    from wines as w
    inner join {{ ref('int_drink_windows') }} as d on d.wine_id = w.wine_id
    where d.missing_peak_year is not null
    union all by name
    select
        'contradictory_peak' as kind,
        'check' as severity,
        w.wine_id,
        'The peak years stated for ' || w.display_name || ' contradict '
        || case when least(c.stated_peak_start, c.stated_peak_end) < c.vintage then 'its vintage' else 'each other' end || ': '
        || concat_ws(' and ', c.stated_peak_start || ' as the first', c.stated_peak_end || ' as the last') || '. Left out: '
        || concat_ws(
            ' and ',
            case when c.peak_start is null then c.stated_peak_start end,
            case when c.peak_end is null then c.stated_peak_end end
        )
        || '. State both years again.' as detail
    from wines as w
    inner join {{ ref('int_wine_claims') }} as c on c.wine_id = w.wine_id
    where c.peak_start is distinct from c.stated_peak_start or c.peak_end is distinct from c.stated_peak_end
    union all by name
    select
        'contradictory_event' as kind,
        'check' as severity,
        c.wine_id,
        c.bottle_id,
        coalesce(w.display_name, 'A bottle') || ' (bottle ' || c.bottle_id || ') is recorded as ' || c.said || '. '
        || case
            when c.was_never_acquired
                then 'It was never acquired, so it is left out of the cellar. Add its acquired event, or add these again with the right bottle_id'
            when c.counts then 'It counts all the same, but one of the dates is wrong. Add that event again with the right one'
            else 'What cannot have happened is left out. Add the wrong event again as it should have been, or as corrected to take it back'
        end
        || ', under the same event_id: of two lines with one id the later counts.' as detail
    from contradictions as c
    left join {{ ref('int_wine_enriched') }} as w on w.wine_id = c.wine_id
    union all by name
    select
        'note_without_bottle' as kind,
        'check' as severity,
        bottle_id,
        'Bottle ' || bottle_id || ' is not on record, but has a tasting note, which is left out (note_id '
        || string_agg(note_id, ', ' order by note_id) || '). Add its acquired event, or add the note again with the right bottle_id,'
        || ' under the same note_id: of two lines with one id the later counts.' as detail
    from {{ ref('raw_tasting_notes') }}
    where bottle_id not in (select bottle_id from {{ ref('int_bottle_states') }})
    group by bottle_id
    union all by name
    select
        'grape_not_authorised' as kind,
        'check' as severity,
        wine_id,
        any_value(w.display_name) || ': ' || string_agg(g.grape, ', ' order by g.grape)
        || ' is not in the EU register''s list of grapes for ' || any_value(g.place_name) || '.' as detail
    from odd_grapes as g
    inner join wines as w using (wine_id)
    group by wine_id
    union all by name
    select
        'unplaced_bottle' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no storage unit.' as detail
    from bottles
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
    from bottles
    where purchase_price_usd is null
    union all by name
    select
        'missing_merchant' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no shop.' as detail
    from bottles
    where merchant is null
    union all by name
    select
        'no_photo' as kind,
        'missing_detail' as severity,
        wine_id,
        bottle_id,
        display_name || ' has no photo.' as detail
    from bottles
    where photo_sha256 is null
    union all by name
    -- Two photos of a shelf or of a glass look alike without being the same bottle. The question matters while either of
    -- the two bottles is on record as being here.
    select
        'near_duplicate_photo' as kind,
        'check' as severity,
        wine_id,
        bottle_id,
        photo_sha256,
        'The photo of ' || coalesce(labels, 'a bottle nobody could read') || ' looks like an earlier one ('
        || left(near_duplicate_of, 12) || '): the same bottle twice?' as detail
    from photos
    where
        near_duplicate_of is not null and photo_role not in ('shelf_scan', 'pour_color')
        and not shows_no_wine and not (is_of_the_gone and is_like_the_gone)
    union all by name
    select
        'unread_photo' as kind,
        case when extraction_status = 'skipped' then 'missing_detail' else 'check' end as severity,
        wine_id,
        bottle_id,
        photo_sha256,
        case extraction_status
            when 'read' then coalesce(unread_bottles::varchar, 'Some') || ' of the bottles in this group photo had no label that could be read.'
            when 'illegible' then 'Nothing could be read in this ' || photo_role || ' photo.'
            when 'refused' then 'The model declined to read this ' || photo_role || ' photo.'
            when 'failed' then 'Reading this ' || photo_role || ' photo failed; it can be read again.'
            else 'This ' || photo_role || ' photo was not read.'
        end as detail
    from photos
    -- The bottles nobody could read are on no record, so they are asked about even when the others are gone.
    where
        (extraction_status <> 'read' and not is_of_the_gone)
        or (extraction_status = 'read' and photo_role = 'haul_group' and coalesce(unread_bottles, 1) > 0)
)

select
    kind || ':' || coalesce(photo_sha256, bottle_id, wine_id, storage_unit) as item_id,
    kind,
    severity,
    wine_id,
    bottle_id,
    photo_sha256,
    detail
from items
