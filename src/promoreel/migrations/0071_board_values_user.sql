-- Removing a member who saved a notice: the notice stays.
alter table board_values drop constraint board_values_updated_by_fkey,
    add constraint board_values_updated_by_fkey
        foreign key (updated_by) references users on delete set null;
