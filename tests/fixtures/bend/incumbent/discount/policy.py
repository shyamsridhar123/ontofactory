def permit(basis_points: int, manager_approved: bool) -> bool:
    return manager_approved or basis_points <= 1000
