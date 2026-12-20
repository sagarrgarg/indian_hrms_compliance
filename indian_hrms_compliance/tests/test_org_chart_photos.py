"""Photos on the org chart and the app's My Team screen.

Who may see whose photo and contact details (people_photos.circle), the thumbnail itself, and the
My Team screen's view around one person. Built on its own people, so it runs on any site with a
company.
"""

import io
import os

from PIL import Image
from werkzeug.datastructures import Headers

import frappe

from indian_hrms_compliance.hr.page.organizational_chart.organizational_chart import (
	get_my_team,
	get_org_chart,
)
from indian_hrms_compliance.hr.people_photos import SIZE, circle, get_photo, photo_urls, versions
from indian_hrms_compliance.tests.utils import HRMSTestSuite

TOP = "photo.top@example.com"
MANAGER = "photo.mgr@example.com"
SUB = "photo.sub@example.com"
OTHER = "photo.other@example.com"
HR = "photo.hr@example.com"
NOBODY = "photo.nobody@example.com"


def jpeg(size=(240, 320), colour=(200, 120, 90)) -> bytes:
	out = io.BytesIO()
	Image.new("RGB", size, colour).save(out, "JPEG")
	return out.getvalue()


class TestOrgChartPhotos(HRMSTestSuite):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = frappe.db.get_value("Company", {}, "name", order_by="creation asc")
		cls.paths = []
		cls.addClassCleanup(cls.remove_files)
		for email, roles in (
			(TOP, []),
			(MANAGER, []),
			(SUB, []),
			(OTHER, []),
			(HR, ["HR Manager"]),
			(NOBODY, []),
		):
			cls.user(email, roles)
		# top
		# +-- manager ------ sub ------ subsub
		# |               +- sub2
		# +-- other -------- othersub
		# +-- hr
		cls.top = cls.employee("ZZ Photo Top", None, TOP)
		cls.manager = cls.employee("ZZ Photo Manager", cls.top, MANAGER)
		cls.sub = cls.employee("ZZ Photo Sub", cls.manager, SUB)
		cls.subsub = cls.employee("ZZ Photo SubSub", cls.sub)
		cls.sub2 = cls.employee("ZZ Photo Sub Two", cls.manager)
		cls.other = cls.employee("ZZ Photo Other", cls.top, OTHER)
		cls.othersub = cls.employee("ZZ Photo OtherSub", cls.other)
		cls.hr = cls.employee("ZZ Photo HR", cls.top, HR)
		for employee in (cls.sub, cls.othersub, cls.other):
			cls.give_photo(employee, jpeg())

	@classmethod
	def remove_files(cls):
		for path in cls.paths:
			if os.path.exists(path):
				os.remove(path)

	def setUp(self):
		frappe.local.response = frappe._dict()
		frappe.local.response_headers = Headers()
		frappe.db.set_value("Employee", self.sub2, "image", None)  # the tests give sub2 photos of their own

	def tearDown(self):
		frappe.set_user("Administrator")

	# ----------------------------------------------------------------- builders
	@staticmethod
	def user(email, roles):
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": email.split("@")[0],
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		if roles:
			frappe.get_doc("User", email).add_roles(*roles)

	@classmethod
	def employee(cls, first_name, reports_to=None, user_id=None):
		return (
			frappe.get_doc(
				{
					"doctype": "Employee",
					"first_name": first_name,
					"company": cls.company,
					"date_of_birth": "1990-05-08",
					"date_of_joining": "2024-01-01",
					"gender": "Female",
					"status": "Active",
					"reports_to": reports_to,
					"user_id": user_id,
					"cell_number": "9800000000",
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	@classmethod
	def give_photo(cls, employee, content, name=None):
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": name or f"zz-photo-{employee}.jpg",
				"attached_to_doctype": "Employee",
				"attached_to_name": employee,
				"is_private": 1,
				"content": content,
			}
		).insert(ignore_permissions=True)
		cls.paths.append(file.get_full_path())
		frappe.db.set_value("Employee", employee, "image", file.file_url)
		return file.file_url

	def photo(self, employee, v=None):
		frappe.local.response = frappe._dict()
		frappe.local.response_headers = Headers()
		get_photo(employee, v)
		return frappe.local.response, frappe.local.response_headers

	# -------------------------------------------------------------------- circle
	def test_each_person_sees_their_chain_their_peers_and_below(self):
		self.assertEqual(
			circle(MANAGER), {self.manager, self.sub, self.subsub, self.sub2, self.top, self.other, self.hr}
		)
		self.assertEqual(circle(SUB), {self.sub, self.subsub, self.sub2, self.manager, self.top})
		self.assertIsNone(circle(HR))
		self.assertEqual(circle(NOBODY), set())

	def test_a_cycle_in_the_reports_to_lines_does_not_hang(self):
		frappe.db.set_value("Employee", self.top, "reports_to", self.subsub)
		self.assertIn(self.top, circle(SUB))
		frappe.db.set_value("Employee", self.top, "reports_to", None)

	# --------------------------------------------------------------------- chart
	def test_the_chart_gives_photos_and_contact_only_within_the_circle(self):
		frappe.set_user(MANAGER)
		people = {p.id: p for p in get_org_chart(self.company)["people"]}
		self.assertTrue(all("image" not in p for p in people.values()))
		self.assertIn("get_photo", people[self.sub].photo)
		self.assertEqual(people[self.sub].cell_number, "9800000000")
		self.assertIsNone(people[self.othersub].photo)  # a photo, but outside the circle
		self.assertIsNone(people[self.othersub].cell_number)
		self.assertIsNone(people[self.othersub].date_of_joining)
		self.assertIsNotNone(people[self.other].photo)  # shares the manager's manager
		frappe.set_user(HR)
		people = {p.id: p for p in get_org_chart(self.company)["people"]}
		self.assertIsNotNone(people[self.othersub].photo)
		self.assertEqual(people[self.othersub].cell_number, "9800000000")

	# ----------------------------------------------------------------- thumbnail
	def test_the_thumbnail_is_a_small_square_jpeg(self):
		frappe.set_user(MANAGER)
		v = versions({self.sub: frappe.db.get_value("Employee", self.sub, "image")})[self.sub]
		response, headers = self.photo(self.sub, v)
		self.assertEqual((response.type, response.content_type), ("download", "image/jpeg"))
		self.assertEqual(response.display_content_as, "inline")
		with Image.open(io.BytesIO(response.filecontent)) as img:
			self.assertEqual((img.format, img.size), ("JPEG", (SIZE, SIZE)))
		self.assertIn("immutable", headers["Cache-Control"])
		_response, headers = self.photo(self.sub, "old")
		self.assertNotIn("immutable", headers["Cache-Control"])

	def test_no_photo_outside_the_circle(self):
		frappe.set_user(MANAGER)
		self.assertRaises(frappe.PermissionError, get_photo, self.othersub)
		frappe.set_user(NOBODY)
		self.assertRaises(frappe.PermissionError, get_photo, self.sub)
		frappe.set_user(HR)
		self.assertEqual(self.photo(self.othersub)[0].content_type, "image/jpeg")

	def test_a_person_without_a_photo_or_with_a_broken_one_has_none(self):
		frappe.set_user(MANAGER)
		self.assertRaises(frappe.DoesNotExistError, get_photo, self.sub2)
		frappe.set_user("Administrator")
		url = self.give_photo(self.sub2, b"\x89PNG\r\n\x1a\n not a picture at all", "zz-photo-broken.png")
		frappe.set_user(MANAGER)
		self.assertRaises(frappe.DoesNotExistError, get_photo, self.sub2)
		self.assertEqual(photo_urls({self.sub2: url}, None), {})  # known now: no address is handed out
		frappe.set_user("Administrator")
		self.give_photo(self.sub2, b"just some notes", "zz-photo-notes.txt")
		frappe.set_user(MANAGER)
		self.assertRaises(frappe.DoesNotExistError, get_photo, self.sub2)
		frappe.db.set_value("Employee", self.sub2, "image", "/private/files/../../site_config.json")
		self.assertRaises(frappe.DoesNotExistError, get_photo, self.sub2)
		self.assertEqual(photo_urls({self.sub2: "https://example.com/x.jpg"}, None), {})

	def test_a_picture_too_big_to_open_has_none(self):
		# 48 million pixels, a few kilobytes on disk: decoding it would take the worker's memory
		out = io.BytesIO()
		Image.new("1", (8000, 6000)).save(out, "PNG")
		self.give_photo(self.sub2, out.getvalue(), "zz-photo-huge.png")
		frappe.set_user(MANAGER)
		self.assertRaises(frappe.DoesNotExistError, get_photo, self.sub2)

	def test_a_file_missing_for_a_while_is_tried_again(self):
		url = self.give_photo(self.sub2, jpeg(colour=(1, 2, 3)), "zz-photo-later.jpg")
		path = frappe.get_doc("File", {"file_url": url}).get_full_path()
		content = open(path, "rb").read()
		os.remove(path)
		frappe.set_user(MANAGER)
		self.assertRaises(frappe.DoesNotExistError, get_photo, self.sub2)
		with open(path, "wb") as f:  # back, as after a restore
			f.write(content)
		self.assertEqual(self.photo(self.sub2)[0].content_type, "image/jpeg")

	def test_the_address_changes_with_the_photo(self):
		url = frappe.db.get_value("Employee", self.other, "image")
		before = photo_urls({self.other: url}, None)[self.other]
		new_url = self.give_photo(self.other, jpeg(colour=(10, 200, 30)), f"zz-photo-new-{self.other}.jpg")
		after = photo_urls({self.other: new_url}, None)[self.other]
		self.assertNotEqual(before, after)
		# the same address with new content (a file replaced in place) is a new version too
		frappe.db.set_value("File", {"file_url": new_url}, "content_hash", "replaced")
		self.assertNotEqual(photo_urls({self.other: new_url}, None)[self.other], after)

	def test_the_thumbnail_turns_a_phone_photo_upright(self):
		# stored wide, shown tall (EXIF orientation 6): the stored left third is the shown top
		img = Image.new("RGB", (300, 100), (0, 0, 255))
		img.paste((255, 0, 0), (0, 0, 100, 100))
		out = io.BytesIO()
		exif = Image.Exif()
		exif[0x0112] = 6
		img.save(out, "JPEG", exif=exif)
		# a site may keep the EXIF of uploads, so the thumbnail must apply the orientation itself
		with self.change_settings("System Settings", {"strip_exif_metadata_from_uploaded_images": 0}):
			self.give_photo(self.subsub, out.getvalue())
		frappe.set_user(MANAGER)
		with Image.open(io.BytesIO(self.photo(self.subsub)[0].filecontent)) as thumb:
			top, bottom = thumb.getpixel((SIZE // 2, 2)), thumb.getpixel((SIZE // 2, SIZE - 3))
		self.assertGreater(top[0], 150)  # red at the top
		self.assertGreater(bottom[2], 150)  # blue at the bottom

	# ------------------------------------------------------------------- my team
	def test_my_team_shows_the_chain_the_peers_and_the_reports(self):
		frappe.set_user(MANAGER)
		data = get_my_team()
		self.assertEqual(data["center"]["id"], self.manager)
		self.assertEqual([c["id"] for c in data["chain"]], [self.top])
		self.assertEqual({c["id"] for c in data["peers"]}, {self.other, self.hr})
		self.assertEqual([c["id"] for c in data["reports"]], [self.sub, self.sub2])  # bigger team first
		reports = {c["id"]: c for c in data["reports"]}
		self.assertTrue(reports[self.sub]["open"])
		self.assertFalse(reports[self.sub2]["open"])  # nobody under them
		self.assertEqual((reports[self.sub]["direct"], reports[self.sub]["team"]), (1, 1))
		self.assertIn("get_photo", reports[self.sub]["photo"])
		self.assertEqual(reports[self.sub]["contact"]["mobile"], "9800000000")
		self.assertEqual(data["center"]["team"], 3)

	def test_my_team_opens_only_below_me(self):
		frappe.set_user(MANAGER)
		data = get_my_team(self.sub)
		self.assertEqual(data["center"]["id"], self.sub)
		self.assertEqual([c["id"] for c in data["chain"]], [self.top, self.manager])
		self.assertEqual([c["id"] for c in data["peers"]], [self.sub2])
		self.assertEqual([c["id"] for c in data["reports"]], [self.subsub])
		self.assertFalse(next(c for c in data["chain"] if c["id"] == self.top)["open"])  # above me
		self.assertTrue(next(c for c in data["chain"] if c["id"] == self.manager)["open"])  # myself
		self.assertRaises(frappe.PermissionError, get_my_team, self.othersub)
		self.assertRaises(frappe.PermissionError, get_my_team, self.other)
		self.assertRaises(frappe.PermissionError, get_my_team, self.top)
		frappe.set_user(HR)
		self.assertEqual(get_my_team(self.othersub)["center"]["id"], self.othersub)
		# the bigger team first, whatever the names say
		self.assertEqual(
			[c["id"] for c in get_my_team(self.top)["reports"]], [self.manager, self.other, self.hr]
		)
		self.assertTrue(next(c for c in get_my_team(self.sub)["chain"] if c["id"] == self.top)["open"])

	def test_my_team_and_the_photos_agree_past_someone_who_left(self):
		# sub has left, subsub still reports to them: not in my tree, so neither opened nor shown
		frappe.db.set_value("Employee", self.sub, "status", "Left")
		try:
			frappe.set_user(MANAGER)
			self.assertNotIn(self.subsub, circle(MANAGER))
			self.assertRaises(frappe.PermissionError, get_my_team, self.subsub)
			self.assertRaises(frappe.PermissionError, get_my_team, self.sub)
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value("Employee", self.sub, "status", "Active")

	def test_my_team_shows_the_day_only_of_my_own_team(self):
		frappe.set_user(MANAGER)
		data = get_my_team()
		self.assertIsNotNone(data["center"]["day"])
		self.assertTrue(all(c["day"] for c in data["reports"]))
		self.assertIsNone(data["chain"][0]["day"])
		self.assertTrue(all(c["day"] is None for c in data["peers"]))
		frappe.set_user(HR)
		self.assertIsNotNone(get_my_team(self.manager)["chain"][0]["day"])
