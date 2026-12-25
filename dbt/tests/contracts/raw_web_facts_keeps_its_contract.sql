-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
select rule, broken_rows
from (
select 'primary_key_unique' as rule, (SELECT COUNT(*) FROM (SELECT reading_id FROM {{ ref('raw_web_facts') }} WHERE reading_id IS NOT NULL GROUP BY reading_id HAVING COUNT(*) > 1)) as broken_rows
union all
select 'reading_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE reading_id IS NULL) as broken_rows
union all
select 'finding_id_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE finding_id IS NULL) as broken_rows
union all
select 'finding_id_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(finding_id, '^[a-f0-9]{64}$')) as broken_rows
union all
select 'wine_name_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(wine_name, '^[^\n]{3,200}$')) as broken_rows
union all
select 'outcome_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE outcome IS NULL) as broken_rows
union all
select 'outcome_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE outcome NOT IN ('found', 'nothing_found')) as broken_rows
union all
select 'search_words_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(search_words, '^[^\n]{1,200}$')) as broken_rows
union all
select 'wanted_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT list_has_all(['producer', 'place', 'grapes', 'colour', 'abv', 'drinking_window', 'taste'], wanted)) as broken_rows
union all
select 'url_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(url, '^https?://[^\s]{3,500}$')) as broken_rows
union all
select 'publisher_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(publisher, '^[^\n]{1,120}$')) as broken_rows
union all
select 'publisher_kind_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE publisher_kind NOT IN ('producer', 'other')) as broken_rows
union all
select 'read_as_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE read_as NOT IN ('page', 'search_extract', 'ai_summary')) as broken_rows
union all
select 'read_on_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE read_on IS NULL) as broken_rows
union all
select 'about_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE about NOT IN ('this_wine', 'any_vintage', 'other_vintage', 'other_wine', 'unclear')) as broken_rows
union all
select 'page_vintage_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE page_vintage < 1800 OR page_vintage > 2100) as broken_rows
union all
select 'about_name_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(about_name, '^[^\n]{1,200}$')) as broken_rows
union all
select 'producer_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(producer, '^[^\n]{1,200}$')) as broken_rows
union all
select 'cuvee_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(cuvee, '^[^\n]{1,200}$')) as broken_rows
union all
select 'appellation_label_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(appellation_label, '^[^\n]{1,200}$')) as broken_rows
union all
select 'region_label_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(region_label, '^[^\n]{1,200}$')) as broken_rows
union all
select 'country_label_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(country_label, '^[^\n]{1,200}$')) as broken_rows
union all
select 'colour_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE colour NOT IN ('white', 'red', 'rose', 'orange')) as broken_rows
union all
select 'sweetness_allowed_values' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE sweetness NOT IN ('dry', 'off_dry', 'sweet')) as broken_rows
union all
select 'abv_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE abv < 0 OR abv > 25) as broken_rows
union all
select 'serve_temp_min_c_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE serve_temp_min_c < 0 OR serve_temp_min_c > 30) as broken_rows
union all
select 'serve_temp_max_c_limits' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE serve_temp_max_c < 0 OR serve_temp_max_c > 30) as broken_rows
union all
select 'taste_words_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(taste_words, '^[^\n]{3,160}$')) as broken_rows
union all
select 'quote_pattern' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE NOT regexp_matches(quote, '^[^\n]{8,160}$')) as broken_rows
union all
select 'recorded_at_required' as rule, (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE recorded_at IS NULL) as broken_rows
union all
select 'one_wine' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE (wine_id IS NULL) = (wine_name IS NULL)) AS q(n)) as broken_rows
union all
select 'a_page_says_where_it_is_and_how_it_was_read' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE outcome = 'found' AND (url IS NULL OR publisher IS NULL OR publisher_kind IS NULL OR read_as IS NULL OR about IS NULL)) AS q(n)) as broken_rows
union all
select 'nothing_found_says_what_was_searched' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE outcome = 'nothing_found' AND (search_words IS NULL OR COALESCE(len(wanted), 0) = 0 OR url IS NOT NULL)) AS q(n)) as broken_rows
union all
select 'a_page_that_counts_has_its_words' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE read_as = 'page' AND about IN ('this_wine', 'any_vintage') AND quote IS NULL AND taste_words IS NULL) AS q(n)) as broken_rows
union all
select 'the_year_of_the_page_fits_what_it_is_about' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE (about = 'other_vintage' AND page_vintage IS NULL) OR (about = 'any_vintage' AND page_vintage IS NOT NULL)) AS q(n)) as broken_rows
union all
select 'shares_belong_to_the_grapes' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE grape_shares IS NOT NULL AND (len(grape_shares) IS DISTINCT FROM len(grapes) OR list_min(grape_shares) <= 0 OR list_sum(grape_shares) > 101 OR list_count(grape_shares) = 0)) AS q(n)) as broken_rows
union all
select 'never_from_vivino' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE contains(lower(url), 'vivino')) AS q(n)) as broken_rows
union all
select 'serving_temperatures_in_order' as rule, (SELECT CASE WHEN n <> 0 THEN GREATEST(n, 1) ELSE 0 END FROM (SELECT COUNT(*) FROM {{ ref('raw_web_facts') }} WHERE serve_temp_min_c > serve_temp_max_c) AS q(n)) as broken_rows
)
where broken_rows > 0
