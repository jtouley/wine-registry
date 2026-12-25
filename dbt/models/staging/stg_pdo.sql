-- French and Italian appellations known only from the PDO register: names and authorised grapes.
select * from {{ staged('ontology_appellations') }} where source = 'pdo_register'
