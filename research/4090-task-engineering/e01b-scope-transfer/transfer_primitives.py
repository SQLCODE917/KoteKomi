"""Source binding and receipts shared with the sealed E01 implementation."""
import scope_validation as v2


class Unavailable(ValueError):
    """A valid intent cannot use the requested source binding."""


def require(condition,reason):
    if not condition:
        raise Unavailable(reason)


def revision(value):
    v2.require(type(value) is int and value>0,'revision must be a positive integer')


def bind(address,records):
    ref=address['source_ref']
    data=records.get(ref['digest'])
    require(data is not None,'reference_not_in_current_catalog')
    record=v2.decode(data)
    require(ref==record['ref'],'scope_reference_mismatch')
    require(address['expected']==record['binding'],'expected_binding_mismatch')
    return record


def receipt(intent,status,reason,*,comparisons=0,provisional=None,detail=None):
    key=intent.get('candidate_id') if type(intent) is dict else None
    result=dict(candidate_id=key if type(key) is str and v2.IDENTIFIER.fullmatch(key) else None,
                status=status,reason=reason,publication_allowed=False,truth_status='unassessed',
                scope_comparisons=comparisons)
    if provisional is not None:
        result['provisional']=provisional
    if detail is not None:
        result['detail']=detail
    return result
