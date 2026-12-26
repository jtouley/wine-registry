-- The wines the review queue asks about: those a bottle is known to hold now, or held to the last. One the owner re-identified is
-- not asked about again. One on order is among them; one whose order came to nothing is not. Of a wine without a bottle in the
-- cellar (is_here) nobody can look at the label any more.
select
    w.wine_id,
    b.is_here,
    w.display_name,
    w.producer,
    w.vintage,
    w.colour,
    w.colour_basis,
    w.colour_basis in ('grape', 'unknown', 'likely_wine', 'likely_place') as lacks_a_colour,
    w.is_sparkling,
    w.grapes,
    w.grapes_basis,
    w.grape_shares,
    w.unknown_grapes,
    w.abv,
    w.appellation_id,
    w.appellation_label,
    q.lacking,
    q.questions,
    n.name as place_name,
    n.colours as place_colours,
    d.window_source,
    d.missing_peak_year,
    d.a_stated_peak_year,
    d.grape_note
from {{ ref('int_wine_enriched') }} as w
inner join {{ ref('int_bought_wines') }} as b on w.wine_id = b.wine_id
inner join {{ ref('int_wine_gaps') }} as q on w.wine_id = q.wine_id
inner join {{ ref('int_drink_windows') }} as d on w.wine_id = d.wine_id
left join {{ ref('ontology_appellations') }} as n on w.appellation_id = n.appellation_id
where b.is_bought
