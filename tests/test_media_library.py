from pathlib import Path
from pc_optimizer import media_library as media, steam_library as steam


def test_vdf_escaped_paths_and_nested_libraries():
    data=steam.parse_vdf('"libraryfolders" { "0" { "path" "D:\\\\Games" "apps" { "4000" "123" } } }')
    assert data['libraryfolders']['0']['path']=='D:\\Games'
    assert data['libraryfolders']['0']['apps']=={'4000':'123'}


def test_capture_discovery_excludes_thumbnails_and_groups_segments(tmp_path):
    shots=tmp_path/'userdata/123/760/remote/4000/screenshots';shots.mkdir(parents=True)
    (shots/'20261025010101_1.jpg').write_bytes(b'jpg')
    (shots/'thumbnails').mkdir();(shots/'thumbnails/duplicate.jpg').write_bytes(b'x')
    bundle=tmp_path/'userdata/123/gamerecordings/video/bg_4000_20261025';bundle.mkdir(parents=True)
    (bundle/'segment.m4s').write_bytes(b'partial')
    entries=media.discover_media([tmp_path],extra_roots=[shots])
    assert len(entries)==2
    assert sum(x.kind=='Steam recording bundle' for x in entries)==1
    assert all(x.game=="Garry's Mod" for x in entries)
    assert not any('thumbnails' in x.path or x.path.endswith('.m4s') for x in entries)
    index=tmp_path/'index.json';media.save_index(entries,index)
    assert index.exists()


def test_missing_capture_open_has_actionable_error(tmp_path):
    import pytest
    with pytest.raises(FileNotFoundError,match='Refresh'):
        media.open_path(tmp_path/'gone.jpg')
