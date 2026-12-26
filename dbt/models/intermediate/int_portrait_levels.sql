-- The level that each wine's portrait rests on, the closest that has enough (macros/portrait.sql).
{{ portrait_level(ref('int_portrait_evidence'), var("portrait")) }}
