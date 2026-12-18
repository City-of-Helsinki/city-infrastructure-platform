# LIIK-734: Data issues found along the way

Issues in the traffic sign data that came up while building the plan–real matcher
([LIIK-734-plan-real-matching.md](LIIK-734-plan-real-matching.md)). Fixing them is outside the scope of LIIK-734.

The lists are not complete inventories: they contain only the cases the analysis happened to find. Data: sanitized
production dump of 2026-12-09.

How they were found: for every plan that already has a real, the linked real was hidden and the matcher was run
again. When it still picked a real with high confidence, the picked real was compared with the hidden one.

## 1. Plans linked to a real of a different sign

`find_suspicious_plan_real_links` lists all such links (120 on this data), see
[LIIK-734-plan-real-matching.md](LIIK-734-plan-real-matching.md#suspicious-existing-links). The cases below are the
ones found first, with the real of the plan's sign that the command also suggests.

The plan is linked to a real whose device type is not the plan's sign, not even through the `code` ↔ `legacy_code`
links. A real of the plan's own sign stands on the same mount, at the same spot (0.00 m from the linked real). The
link probably should point at that real instead.

### Zebra crossing signs (11)

A zebra crossing sign is usually double-sided: one face shows the pedestrian walking right (`E1` / `5111`) and the
other left (`E1_2` / `5112`). Street scans record the faces as two reals at the same spot facing opposite ways. In
these cases the plan is linked to the face of the opposite variant. Whether this matters depends on how the variant
of a plan is meant to be read, so these may be acceptable as they are.

| Plan id | Plan code | Linked real id | Linked code | Real of the plan's variant | Its code |
|---|---|---|---|---|---|
| 15dbe09f-061e-4ac2-bc65-0ed613065514 | 5111 | 2fd1a73d-48d7-4c56-9cfa-a4b3466e90c3 | E1_2 | 7516b572-9d40-4856-bd58-40de56c2020d | E1 |
| 5d10c38d-5781-4ab1-9449-be1ef32e91fb | 5112 | 706a4751-15fb-4f2a-b648-1cbc0a3ff27d | 5111 | ca93cb36-c0f9-4aa8-986d-35b3b79856a8 | 5112 |
| e472b228-8db9-42f5-8bc7-842d4ff1070f | 5112 | a3f0e79f-fa74-4405-96af-a2b14edcd561 | E1 | ba9b04d7-8436-46e9-a3bd-a47b0c3883b2 | E1_2 |
| fd18ee9e-cf10-42e5-ab65-f19f5b8f2588 | 5112 | c1df7a0c-a388-459f-9632-86f66644f229 | E1 | b5948a5d-7f8a-4626-b3c6-89622b4ca030 | E1_2 |
| 21a2dd84-045a-4ad1-a057-2e7a8cf1ce65 | E1_2 | 0c2e581b-f3b3-42c3-b87b-7869c0fa54c3 | 5111 | eec62db4-8565-4134-a682-c019c8955790 | 5112 |
| db3c67b0-c483-4a2c-b333-b8a16516f65a | E1_2 | 34d0a173-8de6-4d93-80c5-23e0e39d8655 | 5111 | 8f4caa47-e857-4432-b110-ffcfca7b9e92 | 5112 |
| 84a143e2-7036-4e6c-b421-d27cc51e0741 | E1_2 | 36a1cde4-1bbc-49d4-9afb-926ad6e57bac | 5111 | ce578590-2e17-413d-8e84-becfc5b71c57 | 5112 |
| a00a8fb0-0efa-4b96-978f-5f1cb1def9ee | E1_2 | 695758dc-daa2-447b-9909-6dcb4ea5a738 | 5111 | c667e861-cbc9-4420-83bb-84f00959391d | 5112 |
| 5f77d8ca-6bd8-444b-a441-f236b2b1ee80 | E1_2 | 8ed88b86-2ac1-45aa-8d8d-35d9f9234e77 | E1 | cf69ed79-7bf1-4345-a3c1-bb9064238a30 | E1_2 |
| 4b3e63f6-a454-44f2-a38c-286297f37995 | E1_2 | b30de8ad-3b80-4914-9232-b26f8d02de96 | 5111 | 7722a389-aa01-495b-b14b-033bb7ed925e | 5112 |
| f8fd17c2-2a8c-4d4d-bb31-0d138bba24ea | E1_2 | cb66f4a0-4411-4642-ac4e-d4f8e8d29fc3 | E1 | eda4a650-beba-450b-992a-a7a0ecb3f60d | E1_2 |

### Other signs (4)

| Plan id | Plan code | Linked real id | Linked code | Real of the plan's sign | Its code |
|---|---|---|---|---|---|
| ee1fd843-b33a-464f-9f63-f4f42efca7b2 | 3742 | 4274b963-a55f-48c7-980b-954d680bf773 | 3732 | 5ab06054-ef22-4d83-ae54-7911067f26c8 | 3742 |
| 3cbf4fd0-2ca0-4b90-8e32-d4556fb1a2ca | 425 | 56abe5bf-14cc-4250-bd6c-6f8c92538cc6 | E5 | f9a53204-5cf2-4cc1-a4e5-b138bfcf0450 | D7.2 |
| ef6edb54-fa1a-4726-9998-46c174edd204 | D3.1 | 0af97c1b-365e-4af5-9a18-34581c5aaa5e | E1_2 | a4416cf8-87e4-4168-a9a5-2e7330466fab | D3.1 |
| 1f9b40b2-0394-43ae-861c-4238b2b44942 | E1 | 6fe47544-9f72-480e-abe4-cd330ba2edda | B5 | 41b8f0d1-4a1a-4be7-bddb-37188d857468 | E1 |

One more case is less clear: plan `f58ccf59-45bf-43df-bf17-7bdd38cae00e` (`423`) is linked to real
`c273584e-cc0f-423b-942b-da351e32c745` (`5512`), while a `D6` real, `fd7ab2b9-7d1b-42f1-a62b-9617c144bc6c`, faces
90° differently on the same mount.

## 2. The same physical sign recorded twice

Two active reals of the same sign under 1 m apart, facing the same way (within 45°). Most are both from
`StreetScan2025`; the rest pair a `StreetScan` real with a `StreetScan2025` one.

| Linked plan id | Plan code | Linked real id | Code | Duplicate real id | Code | Apart (m) | Sources |
|---|---|---|---|---|---|---|---|
| e5be243d-f65b-42a0-a033-0795dae872bb | 3311 | ff110e80-a0c5-4af5-b270-0afcf5954103 | C17 | ed7779a5-f56e-49a2-918d-52e29e429738 | C17 | 0.04 | StreetScan2025 / StreetScan2025 |
| 4e4503ce-6d4c-45c6-a8b8-95cf07cf397b | 371 | cf558927-4c23-402f-b01b-10a9edf9e1c7 | C37 | 81febd37-49f6-4402-9e6d-524ebb1a7428 | C37 | 0.02 | StreetScan2025 / StreetScan2025 |
| e9ab5b7c-1625-4ab5-bae1-aacb371b0fea | 371 | e6d892ee-1ac7-40b9-9a00-a1eb81995cf1 | 371 | c50d1ae4-2a2f-4f49-8095-61d1e4c93c05 | 371 | 0.16 | StreetScan2025 / StreetScan2025 |
| b9c0bb45-0b81-4a4f-81cc-21d50c18dc59 | 4131 | 2d4ae8b3-89bb-49bd-a3f9-fd2c02c05320 | D1.4 | a8ddd72e-316d-41bb-a901-d5f6d3c03f3a | D1.4 | 0.74 | StreetScan2025 / StreetScan2025 |
| b5b5ae6d-b579-416b-ab0f-af665a65177e | 4171 | 19055581-bc52-49fc-94c3-eb841908a676 | D3.1 | 543a1dc7-5255-4e39-b5c2-e526feec2ef8 | D3.1 | 0.00 | StreetScan2025 / StreetScan2025 |
| 182045c1-ae00-46e8-a0e2-57762d5b4b32 | 4171 | 260deeef-5285-4d8b-a479-1b11e3a3a60b | D3.1 | 1fc6ff30-2256-48ec-b72c-e2b5b628f4ba | D3.1 | 0.16 | StreetScan2025 / StreetScan2025 |
| 4c68414b-190d-4560-a69b-e6a90d0aa6a8 | 4171 | d80b5dba-6b89-40c0-b57e-35e0a7cc50e7 | 4171 | 7c066571-3e1c-4afc-8bfd-27ced59e45ef | 4171 | 0.06 | StreetScan2025 / StreetScan2025 |
| 87a25aa6-2d59-4adb-a09b-6606ec344f19 | 424 | 7124cd77-6e2c-46f5-889c-b62689945500 | 424 | b80790fc-e92a-45d5-a967-a3eb34948dba | 424 | 0.00 | StreetScan2025 / StreetScan2025 |
| 92991bb3-0b80-40c1-94a5-c5419c3a90e6 | 5111 | d4ecddf7-c2c7-4dc5-ba2c-7f35a981b12f | E1 | 53b2630c-7587-43ec-b66d-e93290c70848 | E1 | 0.00 | StreetScan2025 / StreetScan2025 |
| 2f473b70-023e-4a38-9958-83a117b8594b | 424 | c935318b-69fd-4084-8569-31c5e434fdd4 | 424 | ccf656b9-3d35-4ac9-bf0b-7567ae9e0775 | D7.1 | 0.75 | StreetScan / StreetScan2025 |
| 67085ed5-0008-46e1-8207-46af5163807d | C17 | 7bdcd80f-2e7d-4f99-9dbd-a93c3d088d67 | C17 | 710148c5-1c5f-4334-84ab-308d1ab65696 | 3311 | 0.15 | StreetScan / StreetScan2025 |
| 311065f2-4f69-4358-91e0-cc7701b14ddc | C38 | 1fa1896c-7788-46b0-8397-8952e8dd77bb | C38 | 60eb3e89-8c99-4860-a128-f19776af41f0 | C38 | 0.13 | StreetScan / StreetScan2025 |
| 7a5780c7-d07e-41e9-ab50-b35877642a28 | E2 | 5aaf7cf4-db27-4a7f-bed4-079fd2ef01ad | E2 | 14b0230c-5922-42b7-b950-04d5ddee1c11 | E2 | 0.02 | StreetScan / StreetScan2025 |

## 3. Two reals of the same sign at the same spot, facing different ways

Same mount, 0.00 m apart, directions about 90–150° apart. These may be two real signs on one pole, or one sign
recorded twice with a wrong direction.

| Linked plan id | Plan code | Linked real id | Code | Other real id | Code | Direction difference |
|---|---|---|---|---|---|---|
| 6cda78f8-5ffd-4486-a34b-e2bc34cb4649 | 333 | d8511daa-982c-4bb0-8543-f9022d02e3b9 | 333 | f9e3da38-c2fd-4986-8508-302ca8837176 | 333 | 147° |
| 1f0d055a-d98e-428f-9745-81da38526b92 | 423 | d9446bfa-fb7c-4f9c-8fa7-acba2fb442c6 | 423 | 404bd4d3-46b6-4522-90f0-d5b05ec14ef5 | 423 | 88° |
| f6c01d66-cde6-418a-886d-269bdcdc558d | E2 | cdfcecfd-25eb-44a1-a989-6e1c339129e3 | 521 | cdaba1f4-f55a-4539-9b0c-538d262de912 | 521 | 91° |

## 4. Plans and reals record additional signs differently

Among plans correctly linked to their real, about a quarter have additional signs that differ from the real's: the
real has additional signs the plan lacks, or the other way round, or the types or counts differ. Additional sign
texts of reals are OCR and may contain errors. This is a general observation, not a list of errors.

## 5. Plan direction is not usable

Almost all traffic sign plans have direction 0 or none, while reals have measured directions. Direction can
therefore not be used to match plans with reals.

## 6. Mount data

- **Mount reals without a mount type.** Over 1,100 of the mount reals that signs on unlinked mount plans point to
  have no mount type.
- **Mount types differ between plans and reals.** Some mount plans are `POLE` while their likely real is `OTHER`,
  `WALL` or `POST`. Whether these are the same is for the people working with the data to judge.
- **The same mount planned twice.** In 141 of 3,181 existing traffic sign links where both mounts are linked, the
  sign real's mount is linked to a different mount plan than the sign plan's mount. In 128 of them (116 pairs of
  mount plans), the two mount plans are under 1 m apart, mostly of the same mount type and from the same Liisu
  import: the same mount planned twice, the sign plan on one copy and the mount real linked to the other. The
  remaining 13 are the same: 11 on pairs of `POLE` plans 1.1–1.8 m apart, one on two `PORTAL` plans 5.9 m apart, and
  one on a `POLE` plan 0.1 m from a real `PORTAL` whose own `PORTAL` plan is 4.9 m away. The sign links themselves
  look right; the signs are under 2 m from their plans. `find_suspicious_plan_real_links` does not list these links,
  because the sign plan's mount plan has no mount real to compare with.

## 7. Signpost data

- **Two signpost plans for one sign.** Plans `36050bf0-7357-4bbd-88a4-58984d116943` (`6512`) and
  `a2f511a5-8a3e-4246-859d-6ab1b7591a45` (`F24.3`) stand at the same spot, and their only candidate is the same real,
  `55c08bbe-b341-4028-a68f-9f957d27807c`. They are probably the same sign planned twice, with old and new style codes.
- **Signpost texts are empty** on all unlinked signpost plans and their candidate reals.
