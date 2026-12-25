-- The nodes this repository describes itself: countries down to climats, with soils, climate and main grapes.
select * from {{ staged('ontology_appellations') }} where source = 'ontology'
